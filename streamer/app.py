import os
import re
import asyncio
from aiohttp import web
from telethon import TelegramClient

API_ID = int(os.environ.get("TELEGRAM_API_ID", "37457570"))
API_HASH = os.environ.get("TELEGRAM_API_HASH", "fcd9e2be074ba2e591fbf663f4cec898")
BOT_TOKEN = os.environ.get("BOLLYHUB_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "9096712179:AAF2t72UJJQUnW5P12MxDphEHFfWFJd1SV4"
CHAT_ID = int(os.environ.get("BOLLYHUB_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "-1004487173033")
TRAILER_CHAT_ID = int(os.environ.get("BOLLYHUB_TRAILER_CHAT_ID") or "-1005650458513")
PORT = int(os.environ.get("PORT", "10000"))

# Initialize Telethon Client
client = TelegramClient("bollyhub_streamer_session", API_ID, API_HASH)

async def health_check(request):
    return web.json_response({
        "status": "online",
        "service": "BollyHub Telegram Cloud MTProto Streamer",
        "chat_id": CHAT_ID,
        "trailer_chat_id": TRAILER_CHAT_ID,
        "streaming_active": True
    }, headers={"Access-Control-Allow-Origin": "*"})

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

async def on_startup(app):
    await client.start(bot_token=BOT_TOKEN)
    print("✅ Telegram Telethon Client Authenticated and Ready for Streaming!")

async def on_cleanup(app):
    await client.disconnect()

def create_app():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/stream/{msg_id}", stream_video)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app

if __name__ == "__main__":
    print(f"🚀 BollyHub MTProto Streamer starting on port {PORT}...")
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
