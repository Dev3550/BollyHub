import os
import re
import sys
import json
import time
import shutil
import asyncio
import aiohttp
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from aiohttp import web
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

API_ID = int(os.environ.get("TELEGRAM_API_ID", "37457570"))
API_HASH = os.environ.get("TELEGRAM_API_HASH", "fcd9e2be074ba2e591fbf663f4cec898")
BOT_TOKEN = os.environ.get("BOLLYHUB_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "9096712179:AAF2t72UJJQUnW5P12MxDphEHFfWFJd1SV4"
CHAT_ID = int(os.environ.get("BOLLYHUB_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "-1004487173033")
TRAILER_CHAT_ID = int(os.environ.get("BOLLYHUB_TRAILER_CHAT_ID") or "-1005650458513")
STORAGE_CHAT_ID = int(os.environ.get("BOLLYHUB_STORAGE_CHAT_ID") or "-1005967420430")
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
BOT_TOKEN_ID = str(BOT_TOKEN).split(":")[0] if ":" in str(BOT_TOKEN) else "default"
TG_STATE = {"connected": False, "last_error": None}
TG_READY_EVENT = asyncio.Event()
TG_INIT_LOCK = asyncio.Lock()
TG_INIT_TASK = None
TG_SESSION_CACHE_PATH = Path(f"/tmp/bollyhub_tg_session_{BOT_TOKEN_ID}.txt")

DIRECT_UPLOAD_ENABLED = os.environ.get("DIRECT_UPLOAD_ENABLED", "true").lower() in ("1", "true", "yes")
BOLLY_DIRECT_ENABLED = os.environ.get("BOLLY_DIRECT_ENABLED", "true").lower() in ("1", "true", "yes")
EXOTIC_DIRECT_ENABLED = os.environ.get("EXOTIC_DIRECT_ENABLED", "false").lower() in ("1", "true", "yes")
DIRECT_WORK_ROOT = Path(os.environ.get("DIRECT_WORK_ROOT", "/tmp/render_upload_work"))
WORKER_LOGS = deque(maxlen=60)
WORKER_LOCK = asyncio.Lock()
WORKER_WAKE = asyncio.Event()
WORKER_STATE = {
    "enabled": DIRECT_UPLOAD_ENABLED,
    "active": False,
    "current_job": "idle",
    "last_cycle_at": None,
    "last_error": None,
    "bollyhub_runs": 0,
    "exotic_runs": 0,
    "mode_preference": "auto",  # auto | bolly | exotic
}

def worker_log(msg: str):
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}"
    if GITHUB_PAT:
        line = line.replace(GITHUB_PAT, "***")
    WORKER_LOGS.append(line)
    print(line, flush=True)

def get_system_metrics():
    mem_total_mb, mem_avail_mb = None, None
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            info = {}
            for line in f:
                if ":" in line:
                    k, v = line.split(":", 1)
                    nums = re.findall(r"\d+", v)
                    if nums:
                        info[k.strip()] = int(nums[0])
            if "MemTotal" in info:
                mem_total_mb = round(info["MemTotal"] / 1024, 1)
            if "MemAvailable" in info:
                mem_avail_mb = round(info["MemAvailable"] / 1024, 1)
    except Exception:
        pass

    tmp_free_gb = None
    try:
        du = shutil.disk_usage("/tmp" if os.path.exists("/tmp") else ".")
        tmp_free_gb = round(du.free / (1024 ** 3), 2)
    except Exception:
        pass

    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        try:
            import imageio_ffmpeg
            ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_path = None

    cgroup_used_mb, cgroup_limit_mb, cgroup_anon_mb, cgroup_file_mb = None, None, None, None
    try:
        for cur_p, lim_p in (
            ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.max"),
            ("/sys/fs/cgroup/memory/memory.usage_in_bytes", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ):
            if os.path.exists(cur_p):
                cgroup_used_mb = round(int(Path(cur_p).read_text().strip()) / (1024 * 1024), 1)
                if os.path.exists(lim_p):
                    raw_lim = Path(lim_p).read_text().strip()
                    if raw_lim.isdigit():
                        lim_val = int(raw_lim) / (1024 * 1024)
                        if lim_val < 65536:
                            cgroup_limit_mb = round(lim_val, 1)
                break
        if os.path.exists("/sys/fs/cgroup/memory.stat"):
            st_txt = Path("/sys/fs/cgroup/memory.stat").read_text()
            for k in ("anon", "file"):
                m_st = re.search(rf"^{k}\s+(\d+)", st_txt, flags=re.MULTILINE)
                if m_st:
                    val = round(int(m_st.group(1)) / (1024 * 1024), 1)
                    if k == "anon":
                        cgroup_anon_mb = val
                    else:
                        cgroup_file_mb = val
    except Exception:
        pass

    return {
        "mem_total_mb": mem_total_mb,
        "mem_available_mb": mem_avail_mb,
        "cgroup_used_mb": cgroup_used_mb,
        "cgroup_limit_mb": cgroup_limit_mb,
        "cgroup_anon_mb": cgroup_anon_mb,
        "cgroup_file_mb": cgroup_file_mb,
        "tmp_free_gb": tmp_free_gb,
        "git_installed": bool(shutil.which("git")),
        "ffmpeg_path": ffmpeg_path,
    }

# Initialize Telethon Client with persistent StringSession (prevents repeat ImportBotAuthorizationRequest FloodWait)
def _load_cached_tg_session_str() -> str:
    env_s = (os.environ.get("BOLLY_TG_SESSION") or os.environ.get("TG_SHARED_STRING_SESSION") or "").strip()
    if env_s:
        return env_s
    for p in (TG_SESSION_CACHE_PATH, Path(f"/tmp/bollyhub_cloud_session_{BOT_TOKEN_ID}.txt")):
        try:
            if p.exists():
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except Exception:
            pass
    return ""

def _save_cached_tg_session_str(sess_str: str):
    if not sess_str:
        return
    try:
        TG_SESSION_CACHE_PATH.write_text(sess_str, encoding="utf-8")
    except Exception:
        pass

client = TelegramClient(StringSession(_load_cached_tg_session_str()), API_ID, API_HASH)
client.flood_sleep_threshold = 60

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
        "storage_chat_id": STORAGE_CHAT_ID,
        "trailer_chat_id": TRAILER_CHAT_ID,
        "streaming_active": TG_STATE["connected"],
        "telegram_state": TG_STATE,
        "github_scheduler_configured": bool(GITHUB_PAT),
        "direct_upload_enabled": DIRECT_UPLOAD_ENABLED,
        "bolly_direct_enabled": BOLLY_DIRECT_ENABLED,
        "exotic_direct_enabled": EXOTIC_DIRECT_ENABLED,
        "worker_state": WORKER_STATE,
    }, headers={"Access-Control-Allow-Origin": "*"})

async def worker_status_handler(request):
    metrics = get_system_metrics()
    bh_stats = None
    ex_summary = None
    bh_stats_file = DIRECT_WORK_ROOT / "BollyHub" / "data" / "daily_upload_stats.json"
    if bh_stats_file.exists():
        try:
            bh_stats = json.loads(bh_stats_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    ex_map_file = DIRECT_WORK_ROOT / "Exotic-Clean" / "data" / "telegram_storage_map.json"
    if ex_map_file.exists():
        try:
            ex_map = json.loads(ex_map_file.read_text(encoding="utf-8"))
            ex_summary = {
                "shows_started": len(ex_map),
                "episodes_stored": sum(len(v.get("episodes", {})) for v in ex_map.values() if isinstance(v, dict)),
            }
        except Exception:
            pass
    return web.json_response({
        "worker_state": WORKER_STATE,
        "system": metrics,
        "bollyhub_daily_stats": bh_stats,
        "exotic_storage_summary": ex_summary,
        "recent_logs": list(WORKER_LOGS),
    }, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_direct_bolly_handler(request):
    if not GITHUB_PAT:
        return web.json_response({"ok": False, "error": "GITHUB_PAT missing"}, status=400)
    WORKER_STATE["mode_preference"] = "bolly"
    WORKER_WAKE.set()
    return web.json_response({"ok": True, "queued": "bollyhub", "worker_state": WORKER_STATE}, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_direct_exotic_handler(request):
    if not GITHUB_PAT:
        return web.json_response({"ok": False, "error": "GITHUB_PAT missing"}, status=400)
    WORKER_STATE["mode_preference"] = "exotic"
    WORKER_WAKE.set()
    return web.json_response({"ok": True, "queued": "exotic", "worker_state": WORKER_STATE}, headers={"Access-Control-Allow-Origin": "*"})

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
    if DIRECT_UPLOAD_ENABLED and (not bolly_res.get("ok") or not exotic_res.get("ok")):
        WORKER_WAKE.set()
    return web.json_response({
        "bollyhub": bolly_res,
        "exotichub_storage": exotic_res,
        "render_direct_worker": WORKER_STATE,
    }, status=200 if (bolly_res.get("ok") or DIRECT_UPLOAD_ENABLED) else 400, headers={"Access-Control-Allow-Origin": "*"})

async def trigger_exotic_storage_handler(request):
    force = request.query.get("force") == "1"
    res = await dispatch_exotic_storage(force=force)
    if DIRECT_UPLOAD_ENABLED and not res.get("ok"):
        WORKER_STATE["mode_preference"] = "exotic"
        WORKER_WAKE.set()
    return web.json_response({"github_dispatch": res, "render_direct_worker": WORKER_STATE}, status=200 if (res.get("ok") or DIRECT_UPLOAD_ENABLED) else 400, headers={"Access-Control-Allow-Origin": "*"})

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

async def get_cached_message(msg_id: int, channel_mode: str = "main"):
    cache_key = f"{channel_mode}:{msg_id}"
    if cache_key in MSG_CACHE:
        return MSG_CACHE[cache_key]

    if channel_mode == "storage":
        order = [STORAGE_CHAT_ID, CHAT_ID, TRAILER_CHAT_ID]
    elif channel_mode == "trailer":
        order = [TRAILER_CHAT_ID, STORAGE_CHAT_ID, CHAT_ID]
    else:
        order = [CHAT_ID, STORAGE_CHAT_ID, TRAILER_CHAT_ID]

    msg = None
    for target_chat in order:
        if not target_chat:
            continue
        try:
            cand = await client.get_messages(target_chat, ids=msg_id)
            if cand and cand.media:
                msg = cand
                break
        except Exception as e:
            print(f"Notice fetching msg {msg_id} from {target_chat}: {e}")

    if msg and msg.media:
        MSG_CACHE[cache_key] = msg
    return msg

async def stream_video(request):
    raw_id = request.match_info.get("msg_id", "").replace(".mp4", "").replace(".mkv", "")
    channel_mode = "main"
    if raw_id.startswith("trailer_") or raw_id.startswith("t"):
        channel_mode = "trailer"
        raw_id = re.sub(r'^(trailer_|t)', '', raw_id)
    elif raw_id.startswith("storage_") or raw_id.startswith("s"):
        channel_mode = "storage"
        raw_id = re.sub(r'^(storage_|s)', '', raw_id)
    q_chat = request.query.get("chat")
    if q_chat in ("trailer", "storage", "main"):
        channel_mode = q_chat

    try:
        msg_id = int(raw_id)
    except ValueError:
        return web.Response(text="Invalid message ID", status=400)

    try:
        if not TG_READY_EVENT.is_set():
            global TG_INIT_TASK
            if TG_INIT_TASK is None or TG_INIT_TASK.done():
                TG_INIT_TASK = asyncio.create_task(init_telegram_client())
            await asyncio.wait_for(TG_READY_EVENT.wait(), timeout=30)
        msg = await get_cached_message(msg_id, channel_mode=channel_mode)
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
    async with TG_INIT_LOCK:
        while not TG_READY_EVENT.is_set():
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    await client.start(bot_token=BOT_TOKEN)
                try:
                    _save_cached_tg_session_str(StringSession.save(client.session))
                except Exception:
                    pass
                TG_STATE["connected"] = True
                TG_STATE["last_error"] = None
                TG_READY_EVENT.set()
                print("✅ Telegram Telethon Client Authenticated and Ready for Streaming!")
                return
            except asyncio.CancelledError:
                break
            except FloodWaitError as fw:
                wait_s = min(int(getattr(fw, "seconds", 60)) + 15, 2400)
                TG_STATE["last_error"] = f"FloodWait {wait_s}s"
                print(f"⏳ Telegram connect FloodWait: sleeping {wait_s}s before retrying...")
                await asyncio.sleep(wait_s)
            except Exception as e:
                TG_STATE["last_error"] = str(e)[:200]
                print(f"⚠️ Telegram connect retrying in 30s: {e}")
                await asyncio.sleep(30)

async def run_subproc_live(cmd: list, cwd: Path, label: str, timeout_sec: int = 2400) -> int:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["GIT_TERMINAL_PROMPT"] = "0"
    cached_s = _load_cached_tg_session_str()
    if cached_s and not env.get("TG_SHARED_STRING_SESSION"):
        env["TG_SHARED_STRING_SESSION"] = cached_s
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    async def _pump():
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            txt = raw.decode("utf-8", errors="replace").rstrip()
            if txt:
                worker_log(f"[{label}] {txt[:220]}")
    try:
        await asyncio.wait_for(_pump(), timeout=timeout_sec)
        return await proc.wait()
    except asyncio.TimeoutError:
        worker_log(f"[{label}] Timeout after {timeout_sec}s; terminating cleanly")
        proc.kill()
        await proc.wait()
        return 124

async def ensure_repo_synced(repo_slug: str, dest: Path):
    DIRECT_WORK_ROOT.mkdir(parents=True, exist_ok=True)
    url = f"https://x-access-token:{GITHUB_PAT}@github.com/{repo_slug}.git"
    if not (dest / ".git").exists():
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        rc = await run_subproc_live(["git", "clone", "--depth", "1", url, str(dest)], DIRECT_WORK_ROOT, repo_slug.split("/")[-1], timeout_sec=120)
        if rc != 0:
            raise RuntimeError(f"git clone failed ({rc}) for {repo_slug}")
    else:
        await run_subproc_live(["git", "-C", str(dest), "remote", "set-url", "origin", url], dest, repo_slug.split("/")[-1], timeout_sec=30)
        await run_subproc_live(["git", "-C", str(dest), "fetch", "origin", "main", "--depth", "1"], dest, repo_slug.split("/")[-1], timeout_sec=60)
        await run_subproc_live(["git", "-C", str(dest), "reset", "--hard", "origin/main"], dest, repo_slug.split("/")[-1], timeout_sec=30)
    await run_subproc_live(["git", "-C", str(dest), "config", "user.name", "BollyHub Render Worker"], dest, repo_slug.split("/")[-1], timeout_sec=20)
    await run_subproc_live(["git", "-C", str(dest), "config", "user.email", "render-worker@users.noreply.github.com"], dest, repo_slug.split("/")[-1], timeout_sec=20)

async def git_commit_and_push(dest: Path, files: list, msg: str, label: str):
    existing = [f for f in files if (dest / f).exists()]
    if not existing:
        return
    await run_subproc_live(["git", "-C", str(dest), "add"] + existing, dest, label, timeout_sec=30)
    diff_rc = await run_subproc_live(["git", "-C", str(dest), "diff", "--staged", "--quiet"], dest, label, timeout_sec=20)
    if diff_rc == 0:
        worker_log(f"[{label}] No new file changes to push.")
        return
    await run_subproc_live(["git", "-C", str(dest), "commit", "-m", msg], dest, label, timeout_sec=30)
    for _ in range(3):
        await run_subproc_live(["git", "-C", str(dest), "pull", "--rebase", "origin", "main"], dest, label, timeout_sec=60)
        rc = await run_subproc_live(["git", "-C", str(dest), "push", "origin", "main"], dest, label, timeout_sec=60)
        if rc == 0:
            worker_log(f"[{label}] GitHub pushed successfully!")
            return
        await asyncio.sleep(3)
    worker_log(f"[{label}] Warning: git push retries failed.")

def bollyhub_quota_remaining(bh_dir: Path, main_limit: int = 5, storage_limit: int = 30) -> int:
    today_ist = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    stats_file = bh_dir / "data" / "daily_upload_stats.json"
    if not stats_file.exists():
        return main_limit + storage_limit
    try:
        data = json.loads(stats_file.read_text(encoding="utf-8"))
        if data.get("date") == today_ist:
            main_done = int(data.get("main_count", min(main_limit, int(data.get("auto_count", 0)))))
            storage_done = int(data.get("storage_count", max(0, int(data.get("auto_count", 0)) - main_done)))
            return max(0, main_limit - main_done) + max(0, storage_limit - storage_done)
    except Exception:
        pass
    return main_limit + storage_limit

async def run_one_direct_cycle():
    async with WORKER_LOCK:
        WORKER_STATE["active"] = True
        WORKER_STATE["last_error"] = None
        WORKER_STATE["last_cycle_at"] = datetime.now(timezone.utc).isoformat()
        flood_cooldown_sec = 0
        try:
            metrics = get_system_metrics()
            if not metrics["git_installed"]:
                raise RuntimeError("git binary is not installed in Render container")

            pref = WORKER_STATE.get("mode_preference", "auto")
            WORKER_STATE["mode_preference"] = "auto"

            # Clean stray temp files first
            for leftover in (
                DIRECT_WORK_ROOT / "BollyHub" / "scripts" / "temp_cloud_movies",
                DIRECT_WORK_ROOT / "Exotic-Clean" / "scripts" / "temp_storage_episodes",
            ):
                if leftover.exists():
                    shutil.rmtree(leftover, ignore_errors=True)

            bh_dir = DIRECT_WORK_ROOT / "BollyHub"
            ex_dir = DIRECT_WORK_ROOT / "Exotic-Clean"

            run_exotic = pref == "exotic" or (pref == "auto" and EXOTIC_DIRECT_ENABLED)
            run_bolly = pref == "bolly" or (pref == "auto" and BOLLY_DIRECT_ENABLED)
            if run_bolly:
                await ensure_repo_synced(GITHUB_REPO, bh_dir)
                rem_quota = bollyhub_quota_remaining(bh_dir, 5, 30)
                tmp_free = get_system_metrics().get("tmp_free_gb") or 0
                if rem_quota > 0 and tmp_free >= 2.2:
                    WORKER_STATE["current_job"] = "bollyhub_movie"
                    worker_log(f"Starting BollyHub 1-movie upload on Render (Remaining today: {rem_quota}/35 [5 Main + 30 Storage] | Free tmp: {tmp_free} GB)...")
                    await run_subproc_live(
                        [sys.executable, "-u", "scripts/telegram_cloud_uploader.py", "--auto", "--limit", "1", "--scheduled", "--main-limit", "5", "--storage-limit", "30", "--daily-limit", "35"],
                        bh_dir,
                        "BollyHub",
                        timeout_sec=2700,
                    )
                    WORKER_STATE["bollyhub_runs"] += 1
                    recent_tail = "\n".join(list(WORKER_LOGS)[-12:])
                    m_fw = re.search(r"FloodWait[^\d]*(\d+)s", recent_tail)
                    if m_fw and not EXOTIC_DIRECT_ENABLED:
                        flood_cooldown_sec = max(flood_cooldown_sec, min(int(m_fw.group(1)) + 15, 1800))
                    await git_commit_and_push(
                        bh_dir,
                        ["data/movies.json", "data/telegram_cloud_uploaded.json", "data/telegram_cloud_skipped.json", "data/telegram_large_deferred.json", "data/daily_upload_stats.json"],
                        "feat(website): Auto-sync uploaded movie from Render worker [skip render]",
                        "BollyHub",
                    )
                elif rem_quota > 0:
                    worker_log(f"Skipping heavy BollyHub movie because /tmp free space is {tmp_free} GB (< 2.2 GB).")
                else:
                    worker_log("Today IST 5 Main + 30 Storage (35/35) BollyHub daily quota complete!")

            # ExoticHub storage only runs on Render if explicitly enabled (EXOTIC_DIRECT_ENABLED=true or /trigger-direct-exotic)
            if run_exotic:
                await ensure_repo_synced(EXOTIC_REPO, ex_dir)
                WORKER_STATE["current_job"] = "exotichub_storage"
                worker_log("Starting ExoticHub 2-episode mini-batch on Render...")
                await run_subproc_live(
                    [sys.executable, "-u", "scripts/telegram_storage_uploader.py", "--max-episodes", "2", "--max-minutes", "10", "--delay", "6"],
                    ex_dir,
                    "ExoticHub",
                    timeout_sec=900,
                )
                WORKER_STATE["exotic_runs"] += 1
                await git_commit_and_push(
                    ex_dir,
                    ["data/telegram_storage_map.json", "data/telegram_storage_skipped.json"],
                    "chore(storage): archive web series episodes via Render worker [skip render]",
                    "ExoticHub",
                )
        except Exception as e:
            WORKER_STATE["last_error"] = str(e)[:240]
            worker_log(f"Worker cycle error: {WORKER_STATE['last_error']}")
        finally:
            WORKER_STATE["current_job"] = "idle"
            WORKER_STATE["active"] = False
        return flood_cooldown_sec

async def direct_cloud_worker_loop():
    await asyncio.sleep(25)
    while True:
        sleep_sec = 15
        try:
            if DIRECT_UPLOAD_ENABLED and GITHUB_PAT:
                fw_sleep = await run_one_direct_cycle()
                if fw_sleep:
                    sleep_sec = fw_sleep
                    worker_log(f"Respecting Telegram FloodWait cooldown: sleeping {sleep_sec}s before next upload cycle...")
                else:
                    bh_dir = DIRECT_WORK_ROOT / "BollyHub"
                    if (not BOLLY_DIRECT_ENABLED or bollyhub_quota_remaining(bh_dir, 5, 30) == 0) and not EXOTIC_DIRECT_ENABLED:
                        sleep_sec = 600
        except asyncio.CancelledError:
            break
        except Exception as e:
            WORKER_STATE["last_error"] = str(e)[:240]
            worker_log(f"Direct worker loop notice: {WORKER_STATE['last_error']}")
            sleep_sec = 30
        WORKER_WAKE.clear()
        try:
            await asyncio.wait_for(WORKER_WAKE.wait(), timeout=sleep_sec)
        except asyncio.TimeoutError:
            pass

async def on_startup(app):
    global TG_INIT_TASK
    # Pure BollyHub worker instances (bollyhub-2) shouldn't make redundant eager bot logins on every boot;
    # streaming server instances (BOLLY_DIRECT_ENABLED=false) connect immediately, while workers connect lazily only if /stream is called.
    if not BOLLY_DIRECT_ENABLED or os.environ.get("FORCE_STREAM_CLIENT", "").lower() in ("1", "true", "yes"):
        TG_INIT_TASK = asyncio.create_task(init_telegram_client())
        app["tg_task"] = TG_INIT_TASK
    else:
        worker_log("Stream Telethon client deferred (worker-only mode -> avoids duplicate bot login FloodWait).")
    if DIRECT_UPLOAD_ENABLED and GITHUB_PAT and (BOLLY_DIRECT_ENABLED or EXOTIC_DIRECT_ENABLED):
        app["worker_task"] = asyncio.create_task(direct_cloud_worker_loop())
        worker_log(f"Render Direct Cloud Worker scheduled (Bolly={BOLLY_DIRECT_ENABLED}, Exotic={EXOTIC_DIRECT_ENABLED}, starts in 25s).")
    else:
        worker_log(f"Direct Cloud Worker inactive (enabled={DIRECT_UPLOAD_ENABLED}, pat={bool(GITHUB_PAT)}).")

async def on_cleanup(app):
    for key in ("tg_task", "worker_task"):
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
    app.router.add_get("/worker-status", worker_status_handler)
    app.router.add_get("/trigger-upload", trigger_upload_handler)
    app.router.add_get("/trigger-exotic-storage", trigger_exotic_storage_handler)
    app.router.add_get("/trigger-direct-bolly", trigger_direct_bolly_handler)
    app.router.add_get("/trigger-direct-exotic", trigger_direct_exotic_handler)
    app.router.add_get("/trigger-repair-audio", trigger_repair_audio_handler)
    app.router.add_get("/stream/{msg_id}", stream_video)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app

if __name__ == "__main__":
    print(f"🚀 BollyHub MTProto Streamer starting on port {PORT}...")
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
