#!/usr/bin/env python3
"""
Repairs existing movies/episodes in data/movies.json that have:
1. Matroska/MKV container instead of web-optimized MP4 (+faststart)
2. Unsupported browser audio codecs (EAC3/AC3) or 5.1/6-channel surround audio (needs stereo AAC -ac 2)
3. Dual-audio tracks missing a secondary-language stream in the Trailer channel for web switching
"""

import os
import re
import sys
import json
import shutil
import asyncio
import argparse
import subprocess
from pathlib import Path
from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeVideo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from telegram_cloud_uploader import (
    API_ID, API_HASH, BOT_TOKEN, CHAT_ID, TRAILER_CHAT_ID, CHANNEL_LINK,
    MOVIES_FILE, fast_upload_file, get_video_metadata, probe_audio_streams,
    format_caption, download_thumbnail
)

FFMPEG_EXE = shutil.which("ffmpeg") or (r"d:\BollyHub\bin\ffmpeg.exe" if os.path.exists(r"d:\BollyHub\bin\ffmpeg.exe") else "ffmpeg")
FFPROBE_EXE = shutil.which("ffprobe") or (r"d:\BollyHub\bin\ffprobe.exe" if os.path.exists(r"d:\BollyHub\bin\ffprobe.exe") else "ffprobe")


def parse_stream_ref(stream_url: str):
    if not stream_url or "/stream/" not in stream_url:
        return None, False
    raw = stream_url.split("/stream/")[-1].split("?")[0].replace(".mp4", "").replace(".mkv", "")
    is_trailer = False
    if raw.startswith("trailer_") or raw.startswith("t"):
        is_trailer = True
        raw = re.sub(r"^(trailer_|t)", "", raw)
    try:
        return int(raw), is_trailer
    except ValueError:
        return None, False


def inspect_stream_health(url: str):
    try:
        res = subprocess.run(
            [FFPROBE_EXE, "-v", "error", "-show_entries",
             "format=format_name:stream=index,codec_type,codec_name,channels:stream_tags=language,title",
             "-of", "json", url],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        fmt = data.get("format", {}).get("format_name", "")
        audio_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
        needs_remux = ("matroska" in fmt) or any(
            s.get("codec_name") not in ("aac", "mp3", "opus") or (s.get("channels") or 2) > 2
            for s in audio_streams
        )
        return {"fmt": fmt, "audio": audio_streams, "needs_remux": needs_remux}
    except Exception as e:
        print(f"  ⚠️ Probe error for {url}: {e}")
        return None


def detect_audio_mapping(audio_streams, title: str):
    num_audio = len(audio_streams)
    hindi_idx = 0
    sec_idx = 1 if num_audio >= 2 else None
    sec_lang_key = "english"
    if num_audio >= 2:
        found_hin = None
        found_sec = None
        for i, st in enumerate(audio_streams):
            lang = (st.get("tags", {}).get("language") or "").lower()
            st_title = (st.get("tags", {}).get("title") or "").lower()
            if lang in ["hin", "hi"] or "hindi" in st_title:
                found_hin = i
            elif lang in ["eng", "en"] or "english" in st_title:
                found_sec = i
                sec_lang_key = "english"
            elif lang in ["tam", "ta"] or "tamil" in st_title:
                found_sec = i
                sec_lang_key = "tamil"
            elif lang in ["tel", "te"] or "telugu" in st_title:
                found_sec = i
                sec_lang_key = "telugu"
            elif lang in ["mal", "ml"] or "malayalam" in st_title:
                found_sec = i
                sec_lang_key = "malayalam"
        if found_hin is not None:
            hindi_idx = found_hin
        if found_sec is not None and found_sec != hindi_idx:
            sec_idx = found_sec
        else:
            sec_idx = 1 if hindi_idx == 0 else 0
            tl = title.lower()
            if "tamil" in tl:
                sec_lang_key = "tamil"
            elif "telugu" in tl:
                sec_lang_key = "telugu"
            elif "malayalam" in tl:
                sec_lang_key = "malayalam"
            else:
                sec_lang_key = "english"
    return hindi_idx, sec_idx, sec_lang_key


async def download_telegram_media(client, chat_id: int, msg_id: int, dest_path: Path):
    msg = await client.get_messages(chat_id, ids=msg_id)
    if not msg or not msg.media:
        return None
    total = msg.file.size or 1
    print(f"  ⬇️ Downloading Msg {msg_id} ({total / (1024*1024):.1f} MB) via Telegram MTProto...", flush=True)
    last_pct = -1
    downloaded = 0
    with open(dest_path, "wb") as f:
        async for chunk in client.iter_download(msg.media, request_size=512 * 1024, chunk_size=512 * 1024):
            f.write(chunk)
            downloaded += len(chunk)
            pct = int((downloaded / total) * 100)
            if pct >= last_pct + 20:
                print(f"  ⬇️ Downloaded: {pct}% ({downloaded / (1024*1024):.1f} MB)", flush=True)
                last_pct = pct
    return msg


async def upload_fixed_video(client, chat_id: int, video_path: Path, thumb_path, caption: str):
    dur, w, h = get_video_metadata(video_path)
    attrs = [DocumentAttributeVideo(duration=dur, w=w, h=h, supports_streaming=True)]
    last_pct = -1
    def progress_cb(cur, tot):
        nonlocal last_pct
        pct = int((cur / tot) * 100)
        if pct >= last_pct + 20:
            print(f"  ⬆️ Uploaded: {pct}% ({cur / (1024*1024):.1f} MB / {tot / (1024*1024):.1f} MB)", flush=True)
            last_pct = pct
    input_file = await fast_upload_file(client, str(video_path), progress_callback=progress_cb, max_workers=4)
    msg = await client.send_file(
        chat_id,
        input_file,
        caption=caption,
        parse_mode="html",
        thumb=str(thumb_path) if thumb_path and Path(thumb_path).exists() else None,
        supports_streaming=True,
        attributes=attrs,
    )
    return msg.id


def run_ffmpeg_mp4(src: Path, dest: Path, primary_idx: int, secondary_idx=None, copy_audio: bool = False):
    cmd = [FFMPEG_EXE, "-y", "-i", str(src), "-map", "0:v:0", "-map", f"0:a:{primary_idx}"]
    if secondary_idx is not None:
        cmd.extend(["-map", f"0:a:{secondary_idx}"])
    cmd.extend(["-sn", "-dn", "-c:v", "copy"])
    if copy_audio:
        cmd.extend(["-c:a", "copy"])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ac", "2"])
    cmd.extend(["-disposition:a:0", "default"])
    if secondary_idx is not None:
        cmd.extend(["-disposition:a:1", "0"])
    cmd.extend([
        "-max_muxing_queue_size", "1024",
        "-movflags", "+faststart",
        "-f", "mp4",
        str(dest),
    ])
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 or not dest.exists() or dest.stat().st_size < 1024 * 1024:
        raise RuntimeError(f"FFmpeg failed: {res.stderr[-300:]}")


async def repair_secondary_streams(client, movie, target_obj, main_chat: int, trailer_chat: int, work_dir: Path, label: str):
    """Ensures existing secondary (English/Tamil/etc.) streams have ONLY 1 audio track (no hidden Hindi default=1)."""
    as_map = target_obj.get("audio_streams") or {}
    changed = False
    for lang_key, url in list(as_map.items()):
        if lang_key == "hindi" or not url:
            continue
        msg_id, is_trailer = parse_stream_ref(url)
        if not msg_id:
            continue
        health = inspect_stream_health(url)
        if not health:
            continue
        if len(health["audio"]) <= 1 and not health["needs_remux"]:
            continue

        src_chat = trailer_chat if is_trailer else main_chat
        print(f"\n🎧 Fixing Dual-Track Leak [{label} -> {lang_key}] Msg {msg_id} (tracks={len(health['audio'])}, needs_remux={health['needs_remux']})")
        raw_file = work_dir / f"secfix_{msg_id}_raw.mp4"
        out_file = work_dir / f"secfix_{msg_id}_single.mp4"
        thumb_file = work_dir / f"secfix_{msg_id}_thumb.jpg"
        try:
            orig_msg = await download_telegram_media(client, src_chat, msg_id, raw_file)
            if not orig_msg or not raw_file.exists():
                continue
            thumb_path = download_thumbnail(movie.get("poster_url"), thumb_file) if movie.get("poster_url") else None
            local_audio = probe_audio_streams(raw_file) or health["audio"]
            hindi_idx, sec_idx, _ = detect_audio_mapping(local_audio, movie.get("title", ""))
            pick_idx = 0
            # Verify track 0 isn't actually Hindi
            if len(local_audio) >= 2:
                t0_lang = (local_audio[0].get("tags", {}).get("language") or "").lower()
                if t0_lang in ("hin", "hi"):
                    pick_idx = sec_idx if sec_idx is not None else 1
            copy_ok = not health["needs_remux"]
            print(f"  ⚡ Extracting SINGLE {lang_key.title()} Track (idx {pick_idx}, copy_audio={copy_ok})...")
            run_ffmpeg_mp4(raw_file, out_file, pick_idx, secondary_idx=None, copy_audio=copy_ok)
            main_post_link = target_obj.get("post_link") or (movie.get("telegram") or {}).get("post_link") or CHANNEL_LINK
            sec_caption = (
                f"🎬 <b>{movie.get('title', label)}</b>\n"
                f"🎧 <b>Audio:</b> {lang_key.title()} Single-Track Stream (Web Player Feed)\n"
                f"⚡ <b>Format:</b> 720p HD • Web-FastStart AAC Stereo\n\n"
                f"📥 <b>Main Channel Hindi Post & Download:</b> {main_post_link}"
            )
            new_sec_id = await upload_fixed_video(client, trailer_chat, out_file, thumb_path, sec_caption)
            as_map[lang_key] = f"https://bollyhub-streamer.onrender.com/stream/t{new_sec_id}.mp4"
            if target_obj is movie and "telegram" in movie and isinstance(movie["telegram"], dict):
                movie["telegram"].setdefault("audio_streams", {})[lang_key] = as_map[lang_key]
            print(f"  ✅ Fixed {lang_key.title()} single-track stream -> t{new_sec_id}.mp4!")
            changed = True
        finally:
            for p in (raw_file, out_file, thumb_file):
                if p.exists():
                    try:
                        p.unlink()
                    except Exception:
                        pass
    return changed


async def repair_single_item(client, movie, target_obj, main_chat: int, trailer_chat: int, work_dir: Path, label: str):
    stream_url = target_obj.get("stream_url") or ""
    msg_id, is_trailer = parse_stream_ref(stream_url)
    if not msg_id or is_trailer:
        return False

    health = inspect_stream_health(stream_url)
    if not health:
        return False

    num_audio = len(health["audio"])
    existing_as = target_obj.get("audio_streams") or {}
    needs_dual = num_audio >= 2 and len(existing_as) < 2
    if not health["needs_remux"] and not needs_dual:
        return False

    print(f"\n🔧 Repairing [{label}] Msg {msg_id} (fmt={health['fmt']}, audio_tracks={num_audio}, needs_remux={health['needs_remux']}, needs_dual={needs_dual})")

    raw_file = work_dir / f"repair_{msg_id}_raw.mkv"
    hin_file = work_dir / f"repair_{msg_id}_hin.mp4"
    sec_file = work_dir / f"repair_{msg_id}_sec.mp4"
    thumb_file = work_dir / f"repair_{msg_id}_thumb.jpg"

    try:
        orig_msg = await download_telegram_media(client, main_chat, msg_id, raw_file)
        if not orig_msg or not raw_file.exists():
            print(f"  ❌ Could not download Msg {msg_id}")
            return False

        thumb_path = download_thumbnail(movie.get("poster_url"), thumb_file) if movie.get("poster_url") else None
        local_audio = probe_audio_streams(raw_file) or health["audio"]
        hindi_idx, sec_idx, sec_lang_key = detect_audio_mapping(local_audio, movie.get("title", ""))

        # Build Hindi-primary MP4
        print(f"  ⚡ Remuxing Hindi-Primary MP4 (Track {hindi_idx} -> 2ch Stereo AAC + FastStart)...")
        run_ffmpeg_mp4(raw_file, hin_file, hindi_idx, sec_idx if len(local_audio) >= 2 else None)

        caption_main = orig_msg.text or format_caption(movie)
        new_main_id = await upload_fixed_video(client, main_chat, hin_file, thumb_path, caption_main)
        new_main_url = f"https://bollyhub-streamer.onrender.com/stream/{new_main_id}.mp4"
        new_post_link = f"https://t.me/c/{str(main_chat)[4:]}/{new_main_id}" if str(main_chat).startswith("-100") else CHANNEL_LINK

        audio_streams_map = {"hindi": new_main_url}

        # Build Secondary-ONLY MP4 if dual audio (single track only -> zero Hindi leak!)
        if len(local_audio) >= 2 and sec_idx is not None and trailer_chat:
            print(f"  ⚡ Remuxing {sec_lang_key.title()}-ONLY MP4 (Track {sec_idx} -> Single-Track Stereo AAC + FastStart)...")
            run_ffmpeg_mp4(raw_file, sec_file, sec_idx, secondary_idx=None)
            sec_caption = (
                f"🎬 <b>{movie.get('title', label)}</b>\n"
                f"🎧 <b>Audio:</b> {sec_lang_key.title()} Dual-Audio Stream (Web Player Feed)\n"
                f"⚡ <b>Format:</b> 720p HD • Web-FastStart AAC Stereo\n\n"
                f"📥 <b>Main Channel Hindi Post & Download:</b> {new_post_link}"
            )
            sec_msg_id = await upload_fixed_video(client, trailer_chat, sec_file, thumb_path, sec_caption)
            audio_streams_map[sec_lang_key] = f"https://bollyhub-streamer.onrender.com/stream/t{sec_msg_id}.mp4"
            print(f"  ✅ Uploaded {sec_lang_key.title()} stream to Trailer Channel: Msg {sec_msg_id}")

        # Update target_obj in catalog
        target_obj["stream_url"] = new_main_url
        target_obj["audio_streams"] = audio_streams_map
        if "message_id" in target_obj:
            target_obj["message_id"] = new_main_id
        if "post_link" in target_obj:
            target_obj["post_link"] = new_post_link

        if target_obj is movie:
            movie["direct_url"] = new_main_url
            movie["has_dual_audio"] = len(audio_streams_map) > 1
            movie["has_subtitles"] = len(audio_streams_map) > 1 or bool(movie.get("has_subtitles"))
            if "telegram" in movie and isinstance(movie["telegram"], dict):
                movie["telegram"]["message_id"] = new_main_id
                movie["telegram"]["stream_url"] = new_main_url
                movie["telegram"]["post_link"] = new_post_link
                movie["telegram"]["audio_streams"] = audio_streams_map

        print(f"  ⭐ Repaired {label}! New Main Msg {new_main_id} | Streams: {list(audio_streams_map.keys())}")
        return True
    finally:
        for p in (raw_file, hin_file, sec_file, thumb_file):
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass


async def main():
    parser = argparse.ArgumentParser(description="Repair existing movies with MKV/EAC3/AC3/5.1 audio or missing dual-audio streams")
    parser.add_argument("--slug", help="Specific movie slug to repair")
    parser.add_argument("--limit", type=int, default=10, help="Max items to repair in this run")
    args = parser.parse_args()

    movies = json.loads(MOVIES_FILE.read_text(encoding="utf-8"))
    main_chat = int(CHAT_ID)
    trailer_chat = int(TRAILER_CHAT_ID)

    client = TelegramClient(str(Path(__file__).resolve().parent / "repair_audio_session"), int(API_ID), API_HASH)
    client.flood_sleep_threshold = 120
    await client.start(bot_token=BOT_TOKEN)

    work_dir = Path(__file__).resolve().parent / "temp_repair"
    work_dir.mkdir(parents=True, exist_ok=True)

    repaired_count = 0
    for movie in movies:
        if repaired_count >= args.limit:
            break
        if args.slug and movie.get("slug") != args.slug:
            continue

        if movie.get("is_series") and movie.get("episodes"):
            for ep in movie["episodes"]:
                if repaired_count >= args.limit:
                    break
                changed = await repair_single_item(
                    client, movie, ep, main_chat, trailer_chat, work_dir,
                    f"{movie.get('slug')}-ep{ep.get('episode_num')}"
                )
                sec_changed = await repair_secondary_streams(
                    client, movie, ep, main_chat, trailer_chat, work_dir,
                    f"{movie.get('slug')}-ep{ep.get('episode_num')}"
                )
                if changed or sec_changed:
                    repaired_count += 1
                    if ep.get("episode_num") == 1:
                        movie["stream_url"] = ep["stream_url"]
                        movie["direct_url"] = ep["stream_url"]
                        movie["audio_streams"] = ep["audio_streams"]
                        movie["has_dual_audio"] = len(ep["audio_streams"]) > 1
                        if "telegram" in movie and isinstance(movie["telegram"], dict):
                            movie["telegram"]["message_id"] = ep["message_id"]
                            movie["telegram"]["stream_url"] = ep["stream_url"]
                            movie["telegram"]["post_link"] = ep["post_link"]
                            movie["telegram"]["audio_streams"] = ep["audio_streams"]
                    MOVIES_FILE.write_text(json.dumps(movies, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            changed = await repair_single_item(
                client, movie, movie, main_chat, trailer_chat, work_dir, movie.get("slug")
            )
            sec_changed = await repair_secondary_streams(
                client, movie, movie, main_chat, trailer_chat, work_dir, movie.get("slug")
            )
            if changed or sec_changed:
                repaired_count += 1
                MOVIES_FILE.write_text(json.dumps(movies, indent=2, ensure_ascii=False), encoding="utf-8")

    await client.disconnect()
    print(f"\n🎉 Repair Complete! Fixed {repaired_count} movie(s)/episode(s).")


if __name__ == "__main__":
    asyncio.run(main())
