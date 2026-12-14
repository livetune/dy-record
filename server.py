"""
dy-record · 抖音直播录制服务
独立的录制项目：取流 + 录制 + 开播监控（每 10 分钟检查一次，开播自动录播）
用法：python server.py   （启动后访问 http://localhost:8001）
"""
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import requests

from recorder import Recorder, StreamUnavailable, RECORD_DIR, find_ffmpeg
from monitor import Monitor

BASE_DIR = Path(__file__).parent
COOKIE_FILE = BASE_DIR / "cookie.txt"
HISTORY_FILE = BASE_DIR / "history.json"

app = FastAPI(title="dy-record 录制服务")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def load_cookie() -> str:
    if not COOKIE_FILE.exists():
        raise HTTPException(500, "未找到 cookie.txt，请先在项目目录创建并粘贴抖音 Cookie")
    cookie = COOKIE_FILE.read_text(encoding="utf-8").strip()
    if not cookie:
        raise HTTPException(500, "cookie.txt 为空，请粘贴抖音 Cookie")
    return cookie


def fetch_room(room_id: str) -> dict:
    cookie = load_cookie()
    headers = {
        "User-Agent": UA,
        "Referer": "https://live.douyin.com/",
        "Content-Type": "application/x-www-form-urlencoded",
        "Cookie": cookie,
    }
    params = {
        "aid": "6383",
        "app_name": "douyin_web",
        "live_id": "1",
        "device_platform": "web",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_name": "Chrome",
        "browser_version": "131.0.0.0",
        "web_rid": room_id,
        "enter_from": "web_live",
        "cookie_enabled": "true",
        "screen_width": "1920",
        "screen_height": "1080",
        "is_wide_screen": "1",
    }
    resp = requests.post(
        "https://live.douyin.com/webcast/room/web/enter/",
        data=params,
        headers=headers,
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def fetch_following() -> list:
    """获取关注列表中正在直播的主播（需登录 Cookie）。"""
    cookie = load_cookie()
    headers = {
        "User-Agent": UA,
        "Referer": "https://live.douyin.com/",
        "Cookie": cookie,
    }
    params = {
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "scene": "aweme_pc_follow_top",
        "update_version_code": "170400",
        "pc_client_type": "1",
        "pc_libra_divert": "Mac",
        "version_code": "170400",
        "version_name": "17.4.0",
        "cookie_enabled": "true",
    }
    resp = requests.get(
        "https://www.douyin.com/webcast/web/feed/follow/",
        params=params,
        headers=headers,
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("status_code") == 20003:
        hint = "Cookie 未登录或已失效，请更新 cookie.txt"
        if "sessionid" not in cookie:
            hint += "（检测到缺少 sessionid 登录态字段，请确认浏览器已登录并复制完整 Cookie）"
        raise HTTPException(401, hint)
    rows = (data.get("data") or {}).get("data") or []
    items = []
    for row in rows:
        room = row.get("room") or {}
        owner = room.get("owner") or {}
        rid = row.get("web_rid")
        if not rid:
            continue
        items.append({
            "room_id": rid,
            "nickname": owner.get("nickname"),
            "title": room.get("title"),
        })
    return items


def parse_room_input(raw: str) -> Optional[str]:
    """从链接 / 房间号中解析出房间号（兼容短链、聚合页 query、纯房间号）"""
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"live\.douyin\.com/([A-Za-z0-9_-]+)", s)
    if m:
        return m.group(1)
    m = re.search(r"[?&]live_web_rid=(\d+)", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]+", s):
        return s
    m = re.search(r"/([A-Za-z0-9_-]+)/?(\?.*)?$", s)
    if m:
        return m.group(1)
    return None


def expand_share_link(url: str) -> Optional[str]:
    """展开抖音分享短链（v.douyin.com/xxx），返回房间号（优先长号 web_rid）。"""
    try:
        resp = requests.get(
            url, headers={"User-Agent": UA}, allow_redirects=True, timeout=15
        )
    except requests.RequestException:
        return None
    final = resp.url
    # 直播分享常重定向到 https://webcast.amemv.com/douyin/webcast/reflow/{web_rid}?...
    m = re.search(r"/reflow/(\d+)", final)
    if m:
        return m.group(1)
    m = re.search(r"live\.douyin\.com/([A-Za-z0-9_-]+)", final)
    if m:
        return m.group(1)
    m = re.search(r"[?&]live_web_rid=(\d+)", final)
    if m:
        return m.group(1)
    return None


# 清晰度优先级（抖音 flv_pull_url 的 key，实测映射）：
# FULL_HD1 = 原画/超清 > HD1 = 高清 > SD1 = 标清 > SD2 = 流畅；ORIGION 保留作历史兼容
RESOLUTIONS = ("FULL_HD1", "HD1", "ORIGION", "SD1", "SD2")


def pick_streams(url_map: dict) -> list:
    """按清晰度从高到低返回流地址列表（最高清在首位）"""
    urls = []
    for r in RESOLUTIONS:
        if url_map.get(r):
            urls.append(url_map[r])
    for v in url_map.values():
        if v not in urls:
            urls.append(v)
    return urls


def parse_stream(data: dict) -> dict:
    rooms = (data.get("data") or {}).get("data") or []
    if not rooms:
        return {}
    room = rooms[0]
    stream = room.get("stream_url") or {}
    flv = stream.get("flv_pull_url") or {}
    hls = stream.get("hls_pull_url_map") or {}

    return {
        "room_id": room.get("id_str") or room.get("id"),
        "title": room.get("title"),
        "status": room.get("status"),
        "user_count": room.get("user_count_str"),
        "nickname": (room.get("owner") or {}).get("nickname"),
        "flv": pick_streams(flv),
        "hls": pick_streams(hls),
    }


# ---------- 录播历史（记录录播过的主播及长房间号） ----------
def _load_history() -> list:
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return []


def _save_history(items: list) -> None:
    HISTORY_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _record_host(nickname: Optional[str], room_id: Optional[str]) -> None:
    """记录/更新一个录播过的主播，优先保留更长的房间号（web_rid）。"""
    nickname = (nickname or "").strip()
    room_id = (room_id or "").strip()
    if not nickname or not room_id:
        return
    items = _load_history()
    now = datetime.now().isoformat(timespec="seconds")
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("nickname") == nickname or it.get("room_id") == room_id:
            it["nickname"] = nickname
            if len(room_id) > len(it.get("room_id") or ""):
                it["room_id"] = room_id
            it["last_recorded_at"] = now
            _save_history(items)
            return
    items.insert(0, {
        "nickname": nickname,
        "room_id": room_id,
        "last_recorded_at": now,
    })
    _save_history(items)


# ---------- 录制管理器（核心逻辑见 recorder.py） ----------
def _reconnect_stream(room_id: str) -> str:
    """断线重连时重新取流；下播或取不到新流地址时抛 StreamUnavailable 停止录制。"""
    info = parse_stream(fetch_room(room_id))
    if info.get("status") != 2:
        raise StreamUnavailable("直播间已下播，停止录制")
    new_url = (info.get("flv") or [None])[0]
    if not new_url:
        raise StreamUnavailable("未取到新流地址，停止录制")
    return new_url


recorder = Recorder(reconnect_fetcher=_reconnect_stream)


class StartReq(BaseModel):
    input: str
    convert: str = "off"


class StopReq(BaseModel):
    task_id: str


# ---------- 开播监控（每 10 分钟检查一次，开播自动录播） ----------
def _monitor_check_room(room_id: str) -> dict:
    """检查直播间，返回解析后的 info（未开播时 status != 2）。"""
    return parse_stream(fetch_room(room_id))


def _monitor_start_record(info: dict) -> dict:
    flv_url = (info.get("flv") or [None])[0]
    if not flv_url:
        raise RuntimeError("未取到 FLV 流地址")
    task = recorder.start(info["room_id"], flv_url, info, convert="off")
    _record_host(info.get("nickname"), info.get("room_id"))
    return task


def _monitor_is_room_recording(room_id: str) -> bool:
    return any(
        t["room_id"] == room_id and t["status"] in ("recording", "reconnecting")
        for t in recorder.list()
    )


monitor = Monitor(
    check_room=_monitor_check_room,
    start_record=_monitor_start_record,
    is_room_recording=_monitor_is_room_recording,
    parse_room=parse_room_input,
)


def _monitor_view(t: dict) -> dict:
    return {
        "id": t["id"],
        "room_id": t["room_id"],
        "nickname": t["nickname"],
        "title": t["title"],
        "status": t["status"],
        "live_status": t["live_status"],
        "added_at": t["added_at"],
        "last_check": t["last_check"],
        "current_task_id": t["current_task_id"],
        "record_count": t["record_count"],
        "error": t["error"],
    }


def _resolve_room(raw: str) -> tuple[str, dict]:
    """解析房间号并取流，返回 (room_id, info)；失败抛 HTTPException。"""
    s = (raw or "").strip()
    room_id = None
    short = re.search(r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?", s)
    if short:
        room_id = expand_share_link(short.group(0))
        if not room_id:
            raise HTTPException(400, "短链解析失败，请确认链接有效或直接粘贴房间号")
    else:
        room_id = parse_room_input(s)
    if not room_id:
        raise HTTPException(400, "无法解析房间号，请粘贴直播间链接或房间号")

    try:
        data = fetch_room(room_id)
    except requests.RequestException as e:
        raise HTTPException(502, f"请求抖音失败: {e}")

    info = parse_stream(data)
    if not info:
        snippet = json.dumps(data, ensure_ascii=False)[:600]
        raise HTTPException(502, f"未解析到直播间信息（房间号 {room_id}），原始返回: {snippet}")
    return room_id, info


@app.get("/api/following")
def following():
    try:
        items = fetch_following()
    except requests.RequestException as e:
        raise HTTPException(502, f"请求抖音失败: {e}")
    return {"items": items}


@app.get("/api/history")
def history_list():
    return {"items": _load_history()}


@app.delete("/api/history")
def history_delete(room_id: str = ""):
    if not room_id:
        _save_history([])
        return {"ok": True}
    items = [it for it in _load_history() if it.get("room_id") != room_id]
    _save_history(items)
    return {"ok": True}


@app.post("/api/monitor/start")
def monitor_start(req: StartReq):
    room_id, info = _resolve_room(req.input)
    target = monitor.add(room_id, info)
    return _monitor_view(target)


@app.post("/api/monitor/stop")
def monitor_stop(req: StopReq):
    if not monitor.remove(req.task_id):
        raise HTTPException(404, "未找到该监控目标")
    return {"ok": True}


@app.get("/api/monitor/list")
def monitor_list():
    return {"items": [_monitor_view(t) for t in monitor.list()]}


def _format_size(n) -> str:
    n = float(n or 0)
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
    return f"{n:.1f} TB"


def _task_view(task: dict) -> dict:
    started = datetime.fromisoformat(task["started_at"])
    stopped = datetime.fromisoformat(task["stopped_at"]) if task["stopped_at"] else datetime.now()
    parts = task.get("parts") or []
    return {
        "id": task["id"],
        "room_id": task["room_id"],
        "title": task["title"],
        "nickname": task["nickname"],
        "status": task["status"],
        "started_at": task["started_at"],
        "stopped_at": task["stopped_at"],
        "duration": int((stopped - started).total_seconds()),
        "size": _format_size(task["bytes"]),
        "file": parts[0] if parts else "",
        "parts": parts,
        "reconnects": task.get("reconnects", 0),
        "convert": task.get("convert", "off"),
        "conv_status": task.get("conv_status", "off"),
        "converted": list(task.get("converted") or []),
        "conv_error": task.get("conv_error"),
        "repair_status": task.get("repair_status", "off"),
        "repair_error": task.get("repair_error"),
        "error": task["error"],
    }


@app.post("/api/record/start")
def record_start(req: StartReq):
    room_id, info = _resolve_room(req.input)

    if info.get("status") != 2:
        raise HTTPException(400, f"该直播间当前未开播（status={info.get('status')}），无法录制")

    flv_url = (info.get("flv") or [None])[0]
    if not flv_url:
        raise HTTPException(502, "未取到 FLV 流地址")

    convert = req.convert if req.convert in ("off", "mp4", "h265") else "off"
    task = recorder.start(room_id, flv_url, info, convert)
    _record_host(info.get("nickname"), info.get("room_id"))
    return _task_view(task)


@app.post("/api/record/stop")
def record_stop(req: StopReq):
    if not recorder.stop(req.task_id):
        raise HTTPException(404, "未找到该录制任务")
    return {"ok": True}


@app.get("/api/record/list")
def record_list():
    return {"items": [_task_view(t) for t in recorder.list()]}


# ---------- 视频库（已录制文件：列表 / 播放 / 删除） ----------
VIDEO_EXTS = {".flv", ".mp4"}


def _safe_video_path(name: str) -> Path:
    """校验文件名，防止路径穿越；返回 records/ 下的文件路径。"""
    name = (name or "").strip()
    if not name or Path(name).name != name or name in (".", ".."):
        raise HTTPException(400, "非法文件名")
    path = RECORD_DIR / name
    if not path.is_file():
        raise HTTPException(404, "文件不存在")
    return path


def _parse_video_name(name: str) -> Optional[dict]:
    """解析录制文件名，返回分组/排序所需字段；无法识别返回 None。

    文件名格式：YYYYMMDD_HHMMSS_主播昵称_房间号[.flv|.mp4]，续片段追加 _pN；
    合并文件：YYYYMMDD_HHMMSS_主播昵称_房间号_merged.mp4
    （兼容旧版无时间段的 YYYYMMDD_主播昵称_房间号_merged.mp4）。
    """
    stem = name
    ext = ""
    for e in VIDEO_EXTS:
        if stem.lower().endswith(e):
            ext = e.lower().lstrip(".")
            stem = stem[: -len(e)]
            break
    if not ext:
        return None
    merged = stem.endswith("_merged")
    if merged:
        stem = stem[: -len("_merged")]
    part = 1
    m = re.search(r"_p(\d+)$", stem)
    if m:
        part = int(m.group(1))
        stem = stem[: m.start()]
    parts = stem.split("_")
    if len(parts) < 3:
        return None
    date = parts[0]
    if not re.fullmatch(r"\d{8}", date):
        return None
    room_id = parts[-1]
    if merged and len(parts) == 3:
        # 旧版合并文件无时间段：date_nickname_roomid_merged
        time_s = ""
        nickname = parts[1]
    else:
        if len(parts) < 4:
            return None
        time_s = parts[1]
        if not re.fullmatch(r"\d{6}", time_s):
            return None
        nickname = "_".join(parts[2:-1])
    return {
        "date": date,
        "time": time_s,
        "room_id": room_id,
        "nickname": nickname,
        "part": part,
        "ext": ext,
    }


def _run_ffmpeg(cmd: list):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:300])


def _merge_files(ffmpeg: str, files: list, out_path: Path):
    """把多个 FLV/MP4 片段（H.264）合并成单个 MP4。失败抛 RuntimeError。"""
    ts_files = []
    list_file = out_path.with_name("." + out_path.stem + "_list.txt")
    try:
        for i, f in enumerate(files, 1):
            ts = out_path.with_name(f".{out_path.stem}_{i}.ts")
            _run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-fflags", "+genpts", "-i", str(f),
                         "-c", "copy", "-bsf:v", "h264_mp4toannexb",
                         "-f", "mpegts", str(ts)])
            ts_files.append(ts)
        lines = "".join(
            "file '" + str(t).replace("\\", "/").replace("'", "'\\''") + "'\n"
            for t in ts_files
        )
        list_file.write_text(lines, encoding="utf-8")
        _run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                     "-f", "concat", "-safe", "0", "-i", str(list_file),
                     "-c", "copy", "-movflags", "+faststart", str(out_path)])
    finally:
        for ts in ts_files:
            try:
                ts.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            list_file.unlink(missing_ok=True)
        except OSError:
            pass


@app.post("/api/videos/merge")
def merge_videos():
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise HTTPException(500, "未检测到 ffmpeg，无法合并。请安装 ffmpeg 并加入 PATH")

    entries = []
    for p in RECORD_DIR.glob("*"):
        if not p.is_file() or p.suffix.lower() not in VIDEO_EXTS:
            continue
        if "_merged" in p.stem:
            continue
        info = _parse_video_name(p.name)
        if info:
            entries.append((info, p))

    groups = {}
    for info, p in entries:
        groups.setdefault((info["date"], info["room_id"]), []).append((info, p))

    merged = []
    errors = []
    for (date, room_id), group in groups.items():
        mp4s = [e for e in group if e[0]["ext"] == "mp4"]
        flvs = [e for e in group if e[0]["ext"] == "flv"]
        if len(mp4s) >= 2:
            targets = mp4s
        elif len(flvs) >= 2:
            targets = flvs
        else:
            continue
        targets.sort(key=lambda e: (e[0]["time"], e[0]["part"]))
        files = [e[1] for e in targets]
        base = targets[0][0]
        out_name = f"{base['date']}_{base['time']}_{base['nickname']}_{base['room_id']}_merged.mp4"
        out_path = RECORD_DIR / out_name
        try:
            _merge_files(ffmpeg, files, out_path)
        except Exception as e:  # noqa: BLE001
            errors.append({"name": out_name, "error": str(e)})
            continue
        removed = []
        for info, p in group:
            try:
                p.unlink(missing_ok=True)
                removed.append(p.name)
            except OSError:
                pass
        merged.append({"out": out_name, "removed": removed, "count": len(files)})

    return {"merged": merged, "errors": errors}


@app.get("/api/videos")
def list_videos():
    items = []
    for p in RECORD_DIR.glob("*"):
        if not p.is_file() or p.suffix.lower() not in VIDEO_EXTS:
            continue
        st = p.stat()
        info = _parse_video_name(p.name) or {}
        items.append({
            "name": p.name,
            "size": _format_size(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "ext": p.suffix.lower().lstrip("."),
            "nickname": info.get("nickname") or "未知主播",
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"items": items}


@app.get("/api/videos/stream")
def stream_video(name: str):
    path = _safe_video_path(name)
    media = "video/mp4" if path.suffix.lower() == ".mp4" else "video/x-flv"
    return FileResponse(path, media_type=media)


@app.delete("/api/videos")
def delete_video(name: str):
    path = _safe_video_path(name)
    path.unlink()
    return {"ok": True}


# 前端资源（只暴露录制页，避免 cookie.txt / server.py 被静态托管泄露）
def _static(path: Path) -> FileResponse:
    """返回前端静态文件，禁用浏览器缓存（改动后刷新即生效）。"""
    return FileResponse(path, headers={"Cache-Control": "no-store"})


@app.get("/")
def index():
    return _static(BASE_DIR / "record.html")


@app.get("/record")
def record_page():
    return _static(BASE_DIR / "record.html")


@app.get("/record.js")
def record_js():
    return _static(BASE_DIR / "record.js")


@app.get("/player")
def player_page():
    return _static(BASE_DIR / "player.html")


@app.get("/player.js")
def player_js():
    return _static(BASE_DIR / "player.js")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="127.0.0.1", port=8001)
