import os
import re
import time
import asyncio
import aiohttp
from datetime import datetime, timezone
from aiohttp import web
from telethon import TelegramClient

API_ID = int(os.environ.get("TELEGRAM_API_ID", "37457570"))
API_HASH = os.environ.get("TELEGRAM_API_HASH", "fcd9e2be074ba2e591fbf663f4cec898")
BOT_TOKEN = os.environ.get("BOLLYHUB_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "9096712179:AAF2t72UJJQUnW5P12MxDphEHFfWFJd1SV4"
CHAT_ID = int(os.environ.get("BOLLYHUB_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "-1004487173033")
TRAILER_CHAT_ID = int(os.environ.get("BOLLYHUB_TRAILER_CHAT_ID") or "-1005650458513")
PORT = int(os.environ.get("PORT", "10000"))

# GitHub Workflow Auto-Dispatcher (triggers GitHub Actions every 30 min when GITHUB_PAT is set)
GITHUB_PAT = os.environ.get("GITHUB_PAT") or os.environ.get("GH_TOKEN") or ""
GITHUB_REPO = os.environ.get("GITHUB_REPO", "Dev3550/BollyHub")
GITHUB_WORKFLOW = os.environ.get("GITHUB_WORKFLOW", "telegram_movie_cloud_uploader.yml")
EXOTIC_REPO = os.environ.get("EXOTIC_REPO", "Dev3550/Exotic-Clean")
EXOTIC_STORAGE_WORKFLOW = os.environ.get("EXOTIC_STORAGE_WORKFLOW", "telegram_storage_uploader.yml")
DISPATCH_INTERVAL_SEC = int(os.environ.get("DISPATCH_INTERVAL_SEC", "1800"))
EXOTIC_DISPATCH_INTERVAL_SEC = int(os.environ.get("EXOTIC_DISPATCH_INTERVAL_SEC", "240"))
DISPATCH_STATE = {"last_dispatch_ts": 0, "last_status": "idle", "total_dispatched": 0}
EXOTIC_DISPATCH_STATE = {"last_dispatch_ts": 0, "last_status": "idle", "total_dispatched": 0}
TG_STATE = {"connected": False, "last_error": None}
TG_READY_EVENT = asyncio.Event()

# Initialize Telethon Client
client = TelegramClient("bollyhub_streamer_session", API_ID, API_HASH)
client.flood_sleep_threshold = 120

async def get_last_github_run_age_sec():
    """Returns seconds since latest GitHub uploader run started (prevents duplicates across Render restarts)."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{GITHUB_WORKFLOW}/runs?per_page=1"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BollyHub-Render-Scheduler"
    }
    if GITHUB_PAT:
        headers["Authorization"] = f"Bearer {GITHUB_PAT}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    runs = data.get("workflow_runs") or []
                    if runs:
                        created = runs[0].get("created_at")
                        if created:
                            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                            return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception as e:
        print(f"Notice checking recent GitHub runs: {e}")
    return None

async def dispatch_github_upload(scheduled: bool = True, force: bool = False):
    if not GITHUB_PAT:
        return {"ok": False, "error": "GITHUB_PAT environment variable not configured on Render"}

    if not force:
        age_sec = await get_last_github_run_age_sec()
        if age_sec is not None and age_sec < (DISPATCH_INTERVAL_SEC - 180):
            DISPATCH_STATE["last_status"] = f"skipped_recent_run_{int(age_sec)}s"
            return {"ok": True, "skipped": True, "reason": f"Latest GitHub run started {int(age_sec)}s ago (< 27m)"}

    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{GITHUB_WORKFLOW}/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_PAT}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BollyHub-Render-Scheduler"
    }
    payload = {
        "ref": "main",
        "inputs": {
            "mode": "auto",
            "limit": "1",
            "scheduled": "true" if scheduled else "false"
        }
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
            if resp.status in (200, 201, 204):
                DISPATCH_STATE["last_dispatch_ts"] = int(time.time())
                DISPATCH_STATE["last_status"] = "dispatched"
                DISPATCH_STATE["total_dispatched"] += 1
                print(f"✅ Render Auto-Dispatcher triggered GitHub Workflow ({GITHUB_WORKFLOW})")
                return {"ok": True, "status": resp.status, "total_dispatched": DISPATCH_STATE["total_dispatched"]}
            err_txt = await resp.text()
            DISPATCH_STATE["last_status"] = f"error_{resp.status}"
            print(f"⚠️ GitHub dispatch failed ({resp.status}): {err_txt[:200]}")
            return {"ok": False, "status": resp.status, "error": err_txt[:200]}

async def dispatch_exotic_storage(force: bool = False):
    if not GITHUB_PAT:
        return {"ok": False, "error": "GITHUB_PAT environment variable not configured on Render"}

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_PAT}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BollyHub-Render-Scheduler"
    }
    if not force:
        try:
            runs_url = f"https://api.github.com/repos/{EXOTIC_REPO}/actions/workflows/{EXOTIC_STORAGE_WORKFLOW}/runs?per_page=3"
            async with aiohttp.ClientSession() as session:
                async with session.get(runs_url, headers=headers, timeout=10) as r:
                    if r.status == 200:
                        runs = (await r.json()).get("workflow_runs") or []
                        queued = [x for x in runs if x.get("status") in ("queued", "waiting")]
                        if queued:
                            EXOTIC_DISPATCH_STATE["last_status"] = "already_queued"
                            return {"ok": True, "skipped": True, "reason": "Exotic storage batch already queued"}
                        running = [x for x in runs if x.get("status") == "in_progress"]
                        if running and running[0].get("created_at"):
                            dt = datetime.fromisoformat(running[0]["created_at"].replace("Z", "+00:00"))
                            age = (datetime.now(timezone.utc) - dt).total_seconds()
                            if age < 180:
                                EXOTIC_DISPATCH_STATE["last_status"] = f"running_{int(age)}s"
                                return {"ok": True, "skipped": True, "reason": f"Exotic batch started {int(age)}s ago (< 3m)"}
        except Exception as e:
            print(f"Notice checking Exotic runs: {e}")

    url = f"https://api.github.com/repos/{EXOTIC_REPO}/actions/workflows/{EXOTIC_STORAGE_WORKFLOW}/dispatches"
    payload = {"ref": "main", "inputs": {"max_episodes": "20"}}
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
            if resp.status in (200, 201, 204):
                EXOTIC_DISPATCH_STATE["last_dispatch_ts"] = int(time.time())
                EXOTIC_DISPATCH_STATE["last_status"] = "dispatched"
                EXOTIC_DISPATCH_STATE["total_dispatched"] += 1
                print(f"✅ Render triggered Exotic Storage Uploader ({EXOTIC_STORAGE_WORKFLOW})")
                return {"ok": True, "status": resp.status, "total_dispatched": EXOTIC_DISPATCH_STATE["total_dispatched"]}
            err_txt = await resp.text()
            EXOTIC_DISPATCH_STATE["last_status"] = f"error_{resp.status}"
            return {"ok": False, "status": resp.status, "error": err_txt[:200]}

async def health_check(request):
    return web.json_response({
        "status": "online",
        "service": "BollyHub Telegram Cloud MTProto Streamer",
        "chat_id": CHAT_ID,
        "trailer_chat_id": TRAILER_CHAT_ID,
        "streaming_active": TG_STATE["connected"],
        "telegram_state": TG_STATE,
        "github_scheduler_configured": bool(GITHUB_PAT),
        "dispatch_interval_sec": DISPATCH_INTERVAL_SEC,
        "exotic_dispatch_interval_sec": EXOTIC_DISPATCH_INTERVAL_SEC,
        "dispatch_state": DISPATCH_STATE,
        "exotic_dispatch_state": EXOTIC_DISPATCH_STATE
    }, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_upload_handler(request):
    force = request.query.get("force") == "1"
    now = int(time.time())
    bolly_res = None
    if not force and DISPATCH_STATE["last_dispatch_ts"] and (now - DISPATCH_STATE["last_dispatch_ts"] < 1500):
        bolly_res = {
            "ok": True,
            "skipped": True,
            "reason": "Recently dispatched within last 25 min (pass ?force=1 to override)",
            "dispatch_state": DISPATCH_STATE
        }
    else:
        bolly_res = await dispatch_github_upload(scheduled=not force, force=force)
    exotic_res = await dispatch_exotic_storage(force=False)
    return web.json_response({"bollyhub": bolly_res, "exotichub_storage": exotic_res}, status=200 if bolly_res.get("ok") else 400, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_exotic_storage_handler(request):
    force = request.query.get("force") == "1"
    res = await dispatch_exotic_storage(force=force)
    return web.json_response(res, status=200 if res.get("ok") else 400, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_repair_audio_handler(request):
    if not GITHUB_PAT:
        return web.json_response({"ok": False, "error": "GITHUB_PAT missing"}, status=400)
    limit = request.query.get("limit", "25")
    slug = request.query.get("slug", "")
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/repair_audio.yml/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_PAT}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BollyHub-Render-Scheduler"
    }
    payload = {"ref": "main", "inputs": {"slug": slug, "limit": str(limit)}}
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
            if resp.status in (200, 201, 204):
                return web.json_response({"ok": True, "status": resp.status, "dispatched": "repair_audio.yml"})
            return web.json_response({"ok": False, "status": resp.status, "error": await resp.text()}, status=400)

# In-Memory Cache for Telegram Message Metadata (Avoids repeated slow Telegram RPC lookups)
MSG_CACHE = {}

async def get_cached_message(msg_id: int, is_trailer: bool = False):
    cache_key = f"{'t:' if is_trailer else 'm:'}{msg_id}"
    if cache_key in MSG_CACHE:
        return MSG_CACHE[cache_key]

    target_chat = TRAILER_CHAT_ID if is_trailer else CHAT_ID
    msg = None
    try:
        msg = await client.get_messages(target_chat, ids=msg_id)
    except Exception as e:
        print(f"Notice fetching msg {msg_id} from {target_chat}: {e}")

    # Fallback to the other channel if not found in primary
    if (not msg or not msg.media) and not is_trailer and TRAILER_CHAT_ID:
        try:
            msg = await client.get_messages(TRAILER_CHAT_ID, ids=msg_id)
            if msg and msg.media:
                target_chat = TRAILER_CHAT_ID
        except Exception:
            pass

    if msg and msg.media:
        MSG_CACHE[cache_key] = msg
    return msg

async def stream_video(request):
    raw_id = request.match_info.get("msg_id", "").replace(".mp4", "").replace(".mkv", "")
    is_trailer = False
    if raw_id.startswith("trailer_") or raw_id.startswith("t"):
        is_trailer = True
        raw_id = re.sub(r'^(trailer_|t)', '', raw_id)
    if request.query.get("chat") == "trailer":
        is_trailer = True

    try:
        msg_id = int(raw_id)
    except ValueError:
        return web.Response(text="Invalid message ID", status=400)

    try:
        if not TG_READY_EVENT.is_set():
            await asyncio.wait_for(TG_READY_EVENT.wait(), timeout=30)
        msg = await get_cached_message(msg_id, is_trailer=is_trailer)
        if not msg or not msg.media:
            return web.Response(text="Movie video media not found in Telegram channel", status=404)

        file_size = msg.file.size
        mime_type = msg.file.mime_type or "video/mp4"

        range_header = request.headers.get("Range")
        from_bytes = 0
        until_bytes = file_size - 1

        if range_header:
            m = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if m:
                from_bytes = int(m.group(1))
                if m.group(2) and int(m.group(2)) < file_size:
                    until_bytes = int(m.group(2))

        req_length = until_bytes - from_bytes + 1

        headers = {
            "Content-Type": mime_type,
            "Content-Range": f"bytes {from_bytes}-{until_bytes}/{file_size}",
            "Content-Length": str(req_length),
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=604800, s-maxage=604800, immutable",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Range, Accept, Origin, Content-Type",
            "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges",
        }

        resp = web.StreamResponse(status=206 if range_header else 200, headers=headers)
        await resp.prepare(request)

        # Telegram MTProto Native 512KB Fast Block Streaming
        bytes_sent = 0
        async for chunk in client.iter_download(
            msg.media,
            offset=from_bytes,
            request_size=512 * 1024,
            chunk_size=512 * 1024
        ):
            await resp.write(chunk)
            bytes_sent += len(chunk)
            if bytes_sent >= req_length:
                break

        await resp.write_eof()
        return resp

    except (ConnectionResetError, asyncio.CancelledError):
        # Client sought or closed browser player cleanly
        return web.Response(status=200)
    except Exception as e:
        print(f"Stream error for msg {msg_id}: {e}")
        return web.Response(text=f"Streaming error: {e}", status=500)

async def init_telegram_client():
    while not TG_READY_EVENT.is_set():
        try:
            await client.start(bot_token=BOT_TOKEN)
            TG_STATE["connected"] = True
            TG_STATE["last_error"] = None
            TG_READY_EVENT.set()
            print("✅ Telegram Telethon Client Authenticated and Ready for Streaming!")
            return
        except asyncio.CancelledError:
            break
        except Exception as e:
            TG_STATE["last_error"] = str(e)[:200]
            print(f"⚠️ Telegram connect retrying in 15s: {e}")
            await asyncio.sleep(15)

async def auto_dispatch_loop():
    await asyncio.sleep(10)
    while True:
        try:
            if GITHUB_PAT:
                await dispatch_github_upload(scheduled=True)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"⚠️ Auto-dispatch loop error: {e}")
        await asyncio.sleep(DISPATCH_INTERVAL_SEC)

async def exotic_auto_dispatch_loop():
    await asyncio.sleep(15)
    while True:
        try:
            if GITHUB_PAT:
                await dispatch_exotic_storage(force=False)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"⚠️ Exotic 4-min loop error: {e}")
        await asyncio.sleep(EXOTIC_DISPATCH_INTERVAL_SEC)

async def on_startup(app):
    app["tg_task"] = asyncio.create_task(init_telegram_client())
    if GITHUB_PAT:
        app["dispatch_task"] = asyncio.create_task(auto_dispatch_loop())
        app["exotic_task"] = asyncio.create_task(exotic_auto_dispatch_loop())
        print(f"⏰ BollyHub Scheduler: {DISPATCH_INTERVAL_SEC}s | ExoticHub Storage Scheduler: {EXOTIC_DISPATCH_INTERVAL_SEC}s")

async def on_cleanup(app):
    for key in ("tg_task", "dispatch_task", "exotic_task"):
        task = app.get(key)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    if client.is_connected():
        await client.disconnect()

def create_app():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/trigger-upload", trigger_upload_handler)
    app.router.add_get("/trigger-exotic-storage", trigger_exotic_storage_handler)
    app.router.add_get("/trigger-repair-audio", trigger_repair_audio_handler)
    app.router.add_get("/stream/{msg_id}", stream_video)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app

if __name__ == "__main__":
    print(f"🚀 BollyHub MTProto Streamer starting on port {PORT}...")
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
