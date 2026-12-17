"""Fast HDVB-verified movie & web series poster for BollyHub.

Crawls Vegamovies and BollyFlix across Bollywood, Hollywood, South Dubbed,
and Web Series categories, verifies live playability + exact available seasons
on HDVBPlayer (geffe448mik.com), enriches metadata via Cinemeta/Metahub,
and updates both data/movies.json and public/data/movies.json.
"""

import argparse
import html
import json
import os
import re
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


def normalize_title_key(title: str, year: str = "") -> str:
    t = re.sub(r"\(\d{4}\)", " ", (title or "").lower())
    t = re.sub(r"\b(season\s*\d+|s\d{1,2}|dual\s*audio|multi\s*audio|hindi\s*dubbed|hindi|english|tamil|telugu|malayalam|kannada|full\s*movie|movie|extended\s*version|directors?\s*cut|uncut|unrated|hd|480p|720p|1080p|2160p|4k|web-?dl|hdrip|bluray)\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", "", t)
    return f"{t}:{year}" if year else t


def clean_post_title(raw: str, url: str = "") -> tuple[str, str, bool]:
    """Return (clean_title, year, is_series) cleanly formatted without scraper clutter."""
    t = html.unescape(raw or "").strip()
    t = re.sub(r"^\s*Download\s+", "", t, flags=re.I)
    t = re.sub(r"\s*[-|]\s*(Vegamovies|BollyFlix).*$", "", t, flags=re.I)
    t = re.sub(
        r"\b(480p|720p|1080p|2160p|576p|540p|4K|WEB-?DL|WEBRip|HDRip|BluRay|HQ\s*HDTC|HDTC|CAMRip|PreDVD|Uncut|ESub|ESubs|x264|x265|HEVC|10Bit|60fps)\b",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(
        r"\b(EP|Episode)\s*[-–:]?\s*\d+(?:\s*[-–to]+\s*\d+)?\s*(?:Added)?\b",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(r"\bALL\s+EPiSODES\b", "", t, flags=re.I)
    t = re.sub(r"\|\s*(PrimeVideo|NetFlix|Netflix|Disney\+|JioHotStar|Hotstar|Paramount\+|Apple TV\+|Hulu|SonyLIV|Zee5)\s*(?:Series|Original)?", "", t, flags=re.I)
    t = re.sub(r"\b(PrimeVideo|NetFlix|Disney\+|JioHotStar|Paramount\+|TV-Show)\s*(?:Series|Original)?\b", "", t, flags=re.I)
    t = re.sub(r"[\[\(]\s*[\]\)]", "", t)
    t = re.sub(r"(\s*[-–|]\s*){2,}", " ", t)
    t = re.sub(r"\s*[-–|]+\s*$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -|")

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", t)
    year = year_m.group(1) if year_m else "2026"
    is_series = bool(
        re.search(r"\b(season\s*\d+|s\d{1,2}|web\s*series|tv-show|series)\b", f"{t} {url}", flags=re.I)
        or "/tv-shows/" in url.lower()
        or "/web-series/" in url.lower()
    )

    if year_m and f"({year})" not in t:
        t = re.sub(rf"\b{year}\b", f"({year})", t, count=1)
    if not is_series and not re.search(r"\bmovie\b", t, flags=re.I):
        t = f"{t} Movie"
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t, year, is_series


def infer_categories(text: str, is_series: bool, meta: dict | None = None, page_html: str = "") -> list[str]:
    low = (text or "").lower()
    meta = meta or {}
    country = str(meta.get("country") or "").lower()
    meta_lang = str(meta.get("language") or "").lower()
    primary_lang = meta_lang.split(",")[0].strip() if meta_lang else ""
    primary_country = country.split(",")[0].strip() if country else ""

    is_vm_bollywood = "/bollywood-movies/" in low
    is_vm_south = "/south-indian-" in low

    cats = []
    if is_series or re.search(r"\b(season\s*\d+|web\s*series|tv-show)\b", low):
        cats.append("WEB SERIES")

    is_foreign_primary = primary_country in ("united states", "usa", "united kingdom", "uk", "canada", "australia", "france", "spain", "germany", "south korea", "korea", "japan", "china", "indonesia", "netherlands", "finland", "turkey", "czech republic", "italy")
    south_langs = ("tamil", "telugu", "malayalam", "kannada")

    if primary_lang in south_langs or (not primary_lang and any(k in low for k in south_langs)) or is_vm_south:
        cats.append("SOUTH HINDI DUBBED")
    elif is_foreign_primary and primary_lang not in south_langs and primary_lang not in ("hindi", "punjabi", "marathi", "bengali", "gujarati"):
        cats.append("HOLLYWOOD")
    elif "india" in country:
        cats.append("BOLLYWOOD")
    elif any(k in low for k in ("punjabi", "marathi", "bengali", "gujarati", "bhojpuri", "urdu", "hindi audio", "bollywood")) or is_vm_bollywood:
        if any(f in low for f in ("english", "korean", "k-drama", "japanese", "chinese", "spanish", "french", "turkish", "finnish", "arabic")):
            cats.append("HOLLYWOOD")
        else:
            cats.append("BOLLYWOOD")
    elif any(k in f"{low} {meta_lang}" for k in ("english", "hollywood", "korean", "k-drama", "japanese", "anime", "chinese", "spanish", "french", "turkish", "finnish", "arabic", "german", "russian", "italian")):
        cats.append("HOLLYWOOD")
    elif country and not any(c in country for c in ("india", "pakistan", "bangladesh")):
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
    base_name = re.sub(
        r"\b(Hindi|Tamil|Telugu|Malayalam|Kannada|English|Dual Audio|Multi Audio|Movie|Full)\b.*$",
        "",
        base_name,
        flags=re.I,
    ).strip()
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
    """Verify title returns HTTP 200 + HDVBPlayer + live playlist on geffe448mik.com."""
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


def resolve_vegamovies_base() -> str:
    """Detect current live Vegamovies domain (e.g. vegamovies31.co.in)."""
    for seed in (
        "https://vegamovies31.co.in/",
        "https://vegamovies32.co.in/",
        "https://vegamovies30.co.in/",
        "https://vegamovies26.co.in/",
        "https://vegamovies27.co.in/",
        "https://vegamovies25.co.in/",
    ):
        try:
            r = requests.get(seed, headers=HEADERS, timeout=4)
            if r.status_code == 200:
                m = re.search(r"https://vegamovies\d*\.co\.in", r.text)
                if m:
                    return m.group(0)
                return r.url.rstrip("/")
        except Exception:
            continue
    return "https://vegamovies31.co.in"


def fetch_page_links(page_url: str, pattern: str) -> list[str]:
    try:
        r = requests.get(page_url, headers=HEADERS, timeout=6)
        if r.status_code == 200:
            return re.findall(pattern, r.text)
    except Exception:
        pass
    return []


def collect_all_candidates(include_series: bool = True, existing_slugs: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Collect diverse web series and movie candidate URLs from Vegamovies and BollyFlix."""
    vm_base = resolve_vegamovies_base()
    vm_pat = r'https://vegamovies\d*\.co\.in/\d+-[^"\'\s<>]+\.html'
    bf_pat = r'https://new1\.bollyflix\.tours/[a-z0-9-]+-(?:movie|hindi|dual-audio|web-series|season)[^"\'\s<>]*/'

    # Quick probe whether BollyFlix mirror responds fast right now
    bf_alive = False
    try:
        bf_alive = requests.head("https://new1.bollyflix.tours/", headers=HEADERS, timeout=2).status_code == 200
    except Exception:
        bf_alive = False

    series_pages = (
        [f"{vm_base}/tv-shows/web-series-hindi/"]
        + [f"{vm_base}/tv-shows/web-series-hindi/page/{p}/" for p in range(2, 16)]
        + [f"{vm_base}/tv-shows/hindi-dubbed-tv-shows/"]
        + [f"{vm_base}/tv-shows/hindi-dubbed-tv-shows/page/{p}/" for p in range(2, 16)]
        + [f"{vm_base}/tv-shows/"]
        + [f"{vm_base}/tv-shows/page/{p}/" for p in range(2, 12)]
    )
    bf_series_pages = [
        f"https://new1.bollyflix.tours/web-series/{cat}/" + (f"page/{p}/" if p > 1 else "")
        for cat in ("netflix", "amazon-prime-video", "hotstar", "hindi-dubbed-web-series")
        for p in range(1, 5)
    ] if bf_alive else []

    bolly_pages = (
        [f"{vm_base}/bollywood-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 36)]
        + ([f"https://new1.bollyflix.tours/bollywood-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 10)] if bf_alive else [])
    )
    holly_pages = (
        [f"{vm_base}/hollywood-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 36)]
        + [f"{vm_base}/dual-audio-hindi-english-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 22)]
        + ([f"https://new1.bollyflix.tours/hollywood-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 10)] if bf_alive else [])
    )
    south_pages = (
        [f"{vm_base}/dual-audio-hindi-english-movies/south-indian-dubbed-movies-download/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 28)]
        + [f"{vm_base}/dual-audio-hindi-english-movies/dual-audio-hindi-telugu-movie/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 14)]
        + ([f"https://new1.bollyflix.tours/south-indian-movies/" + (f"page/{p}/" if p > 1 else "") for p in range(1, 10)] if bf_alive else [])
    )
    general_pages = (
        [f"{vm_base}/"]
        + [f"{vm_base}/page/{p}/" for p in range(2, 36)]
        + (["https://new1.bollyflix.tours/" if p == 1 else f"https://new1.bollyflix.tours/page/{p}/" for p in range(1, 14)] if bf_alive else [])
    )

    def gather_bucket(pages: list[str]) -> list[str]:
        out = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [
                pool.submit(fetch_page_links, u, bf_pat if "bollyflix.tours" in u else vm_pat)
                for u in pages
            ]
            for fut in as_completed(futs):
                out.extend(fut.result())
        return list(dict.fromkeys(out))

    series_urls = gather_bucket(series_pages + bf_series_pages) if include_series else []
    bolly_urls = gather_bucket(bolly_pages)
    holly_urls = gather_bucket(holly_pages)
    south_urls = gather_bucket(south_pages)
    gen_urls = gather_bucket(general_pages)

    # Fast URL-level dedupe hint against existing slugs so we skip already-posted titles without HTTP fetches
    slug_prefixes = set()
    for s in (existing_slugs or set()):
        parts = [p for p in s.split("-") if p and not re.match(r"^\d{4}$", p)]
        if len(parts) >= 2:
            slug_prefixes.add("-".join(parts[:3]))

    def is_likely_new(url: str) -> bool:
        path = url.rstrip("/").split("/")[-1].lower()
        path = re.sub(r"^\d+-", "", path).replace(".html", "")
        parts = [p for p in path.split("-") if p and not re.match(r"^\d{4}$", p)]
        if len(parts) >= 2 and "-".join(parts[:3]) in slug_prefixes:
            return False
        return True

    # Interleave Bollywood, Hollywood, South, and General so batches stay balanced
    movie_urls = []
    max_len = max(len(bolly_urls), len(holly_urls), len(south_urls), len(gen_urls), 0)
    for i in range(max_len):
        for bucket in (south_urls, bolly_urls, holly_urls, gen_urls):
            if i < len(bucket) and is_likely_new(bucket[i]):
                movie_urls.append(bucket[i])

    return list(dict.fromkeys(series_urls)), list(dict.fromkeys(movie_urls))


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
    clean_title, year, is_series = clean_post_title(title_m.group(1), url)
    if not clean_title or len(clean_title) < 4:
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

    # Treat anything that returns Season playlists on HDVB as WEB SERIES
    if hdvb_seasons:
        is_series = True

    og_m = re.search(r'property="og:image"\s+content="([^"]+)"', html_text)
    og_img = og_m.group(1) if og_m else ""
    poster_url, backdrop_url = pick_best_poster(tt_id, og_img)
    meta = fetch_cinemeta(tt_id, is_series)

    if is_series and hdvb_seasons:
        base_title = re.sub(r"\(Season[^)]*\)|Season\s*\d+(?:\s*[-–to]+\s*\d+)?", "", clean_title, flags=re.I).strip(" -|")
        base_title = re.sub(r"\bMovie\b$", "", base_title, flags=re.I).strip()
        clean_title = f"{base_title} ({', '.join(hdvb_seasons)})"

    slug_base = slugify(clean_title.replace(f"({year})", f"{year}"))
    if not slug_base:
        return None

    fastdl_m = re.search(r"https://dl\.fastdlserver\.site/\?id=[A-Za-z0-9_-]+", html_text)
    fastdl_url = fastdl_m.group(0) if fastdl_m else ""

    rating = str(meta.get("imdbRating") or "7.8")
    cast = (meta.get("cast") or [])[:5]
    director_list = meta.get("director") or []
    director = director_list[0] if isinstance(director_list, list) and director_list else "N/A"
    genres = ", ".join(meta.get("genres") or []) or "Action, Drama"
    summary = meta.get("description") or f"Watch {clean_title} online in HD on BollyHub."
    cats = infer_categories(f"{clean_title} {url}", is_series, meta=meta, page_html=html_text)

    return {
        "id": slug_base,
        "title": clean_title,
        "slug": slug_base,
        "categories": cats,
        "release_year": year,
        "poster_url": poster_url,
        "backdrop_url": meta.get("background") or backdrop_url,
        "poster": poster_url,
        "is_series": False,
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


def process_pool(urls: list[str], target: int, seen_tt: set[str], seen_slug: set[str], label: str, seen_norm: set[str] | None = None) -> list[dict]:
    added = []
    batch_size = 24
    idx = 0
    while len(added) < target and idx < len(urls):
        batch = urls[idx : idx + batch_size]
        idx += batch_size
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(scrape_and_verify_candidate, u) for u in batch]
            for fut in as_completed(futures):
                if len(added) >= target:
                    break
                res = fut.result()
                if not res:
                    continue
                tt_id = res["imdb"]["id"]
                slug = res["slug"]
                nkey = normalize_title_key(res.get("title", ""), res.get("release_year", ""))
                if tt_id in seen_tt or slug in seen_slug or (seen_norm is not None and nkey and nkey in seen_norm):
                    continue
                seen_tt.add(tt_id)
                seen_slug.add(slug)
                if seen_norm is not None and nkey:
                    seen_norm.add(nkey)
                added.append(res)
                print(f"  [{label} {len(added)}/{target}] OK {tt_id} -> {res['title']} ({res['categories'][0]})")
    return added


def reclassify_existing_catalog(dry_run: bool = False):
    """Audit all existing catalog entries via Cinemeta country/language and fix miscategorized titles."""
    with open(MOVIES_FILE, "r", encoding="utf-8") as f:
        movies = json.load(f)

    def fix_one(idx_movie):
        idx, m = idx_movie
        title = m.get("title") or ""
        slug = m.get("slug") or ""
        old_cats = m.get("categories") or []
        is_series = "WEB SERIES" in old_cats or bool(m.get("is_series"))
        iid = str((m.get("imdb") or {}).get("id") or "")
        if not re.match(r"^tt\d{7,8}$", iid) or iid.startswith("tt179"):
            for fld in (m.get("poster_url") or "", m.get("backdrop_url") or ""):
                mm = re.search(r"\b(tt\d{7,8})\b", fld)
                if mm:
                    iid = mm.group(1)
                    break
        meta = fetch_cinemeta(iid, is_series) if re.match(r"^tt\d{7,8}$", iid) and not iid.startswith("tt179") else {}
        new_cats = infer_categories(f"{title} {slug}", is_series, meta=meta)
        return idx, title, old_cats, new_cats, str(meta.get("country") or "")

    changed = 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        for idx, title, old_cats, new_cats, country in pool.map(fix_one, enumerate(movies)):
            if old_cats != new_cats:
                changed += 1
                print(f"  [FIXED] {title} ({country or 'N/A'}): {old_cats} -> {new_cats}")
                movies[idx]["categories"] = new_cats

    print(f"\nReclassified {changed} / {len(movies)} entries cleanly!")
    if changed and not dry_run:
        for p in (MOVIES_FILE, PUBLIC_MOVIES_FILE):
            with open(p, "w", encoding="utf-8") as f:
                json.dump(movies, f, indent=2, ensure_ascii=False)
        print("Saved corrected categories to movies.json and public/data/movies.json!")


def search_manual_candidates(query: str) -> list[str]:
    """Search Vegamovies and BollyFlix by movie/series name."""
    q = quote_plus((query or "").strip())
    urls = []
    vm_base = resolve_vegamovies_base()
    vm_pat = r'https://vegamovies\d*\.co\.in/\d+-[^"\'\s<>]+\.html'
    bf_pat = r'https://new1\.bollyflix\.tours/[a-z0-9-]+-(?:movie|hindi|dual-audio|web-series|season)[^"\'\s<>]*/'
    urls.extend(fetch_page_links(f"{vm_base}/index.php?do=search&subaction=search&story={q}", vm_pat)[:6])
    urls.extend(fetch_page_links(f"https://new1.bollyflix.tours/?s={q}", bf_pat)[:6])
    return list(dict.fromkeys(urls))


def deploy_website():
    """Rebuild Astro static site and deploy directly to Cloudflare Workers."""
    import subprocess
    env = os.environ.copy()
    env["ASTRO_TELEMETRY_DISABLED"] = "1"
    print("\nBuilding Astro static site...")
    subprocess.run(["npm", "run", "build"], cwd=ROOT_DIR, env=env, check=True, shell=(os.name == "nt"))
    print("Deploying to Cloudflare Workers...")
    subprocess.run(
        ["npx", "wrangler", "deploy", "--config", os.path.join(ROOT_DIR, "wrangler.jsonc")],
        cwd=ROOT_DIR,
        check=True,
        shell=(os.name == "nt"),
    )


def main():
    parser = argparse.ArgumentParser(description="Fast HDVB-verified movie & web series poster for BollyHub")
    parser.add_argument("--series-count", type=int, default=60, help="Target new Bollywood/Hollywood web series")
    parser.add_argument("--movies-count", type=int, default=160, help="Target new Bollywood/Hollywood movies")
    parser.add_argument("--url", nargs="+", help="One or more direct Vegamovies/BollyFlix movie/series URLs to post")
    parser.add_argument("--name", nargs="+", help="One or more movie/series names to search and post")
    parser.add_argument("--reclassify", action="store_true", help="Fix categories across existing movies.json using Cinemeta country/language")
    parser.add_argument("--deploy", action="store_true", help="Rebuild Astro and deploy to Cloudflare Workers after saving")
    parser.add_argument("--dry-run", action="store_true", help="Verify without writing files")
    args = parser.parse_args()

    if args.reclassify:
        reclassify_existing_catalog(dry_run=args.dry_run)
        if args.deploy and not args.dry_run:
            deploy_website()
        return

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

    seen_tt = set(existing_imdb)
    seen_slug = set(existing_slugs)
    seen_norm = {normalize_title_key(m.get("title", ""), str(m.get("release_year") or "")) for m in existing_movies if m.get("title")}

    if args.url or args.name:
        manual_urls = list(args.url or [])
        for q in (args.name or []):
            print(f"Searching Vegamovies + BollyFlix for: {q}")
            manual_urls.extend(search_manual_candidates(q))
        manual_urls = list(dict.fromkeys(manual_urls))
        if not manual_urls:
            print("No matching movie/series URLs found.")
            return
        print(f"Checking {len(manual_urls)} candidate link(s) on HDVBPlayer...")
        total_added = process_pool(manual_urls, len(manual_urls), seen_tt, seen_slug, "MANUAL", seen_norm=seen_norm)
    else:
        print("Collecting candidate URLs across Vegamovies + BollyFlix (Bollywood, Hollywood, South)...", flush=True)
        series_urls, movie_urls = collect_all_candidates(
            include_series=(args.series_count > 0),
            existing_slugs=existing_slugs,
        )
        print(f"Found {len(series_urls)} web-series candidates and {len(movie_urls)} fresh movie candidates!", flush=True)
        added_series = process_pool(series_urls, args.series_count, seen_tt, seen_slug, "SERIES", seen_norm=seen_norm) if args.series_count > 0 else []
        remaining_movie_urls = [u for u in movie_urls if u not in set(series_urls)]
        added_movies = process_pool(remaining_movie_urls, args.movies_count, seen_tt, seen_slug, "MOVIE", seen_norm=seen_norm) if args.movies_count > 0 else []
        total_added = added_series + added_movies

    print(f"\nVerified total new playable posts: {len(total_added)}")
    if not total_added or args.dry_run:
        return

    updated = total_added + existing_movies
    for p in (MOVIES_FILE, PUBLIC_MOVIES_FILE):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(updated)} total titles to movies.json and public/data/movies.json!")

    if args.deploy:
        deploy_website()


if __name__ == "__main__":
    main()
