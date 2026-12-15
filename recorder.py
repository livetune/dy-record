"""
摸鱼直播 · 录制模块
独立于 server.py：requests 流式下载 FLV + 断线自动重连续录（分片段）+ ffmpeg 转码。

通过 reconnect_fetcher 回调解耦抖音取流逻辑，可在任意后端中复用。
"""
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import requests

BASE_DIR = Path(__file__).parent
RECORD_DIR = BASE_DIR / "records"

# 录制下载直播流使用的 UA / Referer（与 server.py 的抖音接口请求头语义独立）
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
REFERER = "https://live.douyin.com/"


class StreamUnavailable(Exception):
    """重连时无法继续（下播 / 取不到新流地址），应停止录制。"""


def find_ffmpeg() -> Optional[str]:
    """定位 ffmpeg 可执行文件，返回完整路径；找不到返回 None。

    优先用 shutil.which（依赖当前进程 PATH）；若当前进程 PATH 尚未刷新
    （例如 winget 安装后未重启终端），再回退到 WinGet 的固定安装位置。
    """
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if local.parts:
        candidates = [
            local / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe",
            local / "Microsoft" / "WinGet" / "Packages"
            / "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe"
            / "ffmpeg-9.1-full_build" / "bin" / "ffmpeg.exe",
        ]
        for p in candidates:
            if p.is_file():
                return str(p)
    return None


CONVERT_PRESETS = {
    # input：输入侧选项（放在 -i 之前），+genpts 重新生成连续时间戳，修复抖音 FLV 时长异常
    # output：输出侧选项（放在 -i 之后）
    "mp4": {
        "input": ["-fflags", "+genpts"],
        "output": ["-c", "copy", "-movflags", "+faststart"],      # 无损转封装，体积不变
    },
    "h265": {
        "input": ["-fflags", "+genpts"],
        "output": ["-c:v", "libx265", "-crf", "28", "-preset", "medium",
                   "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"],  # H.265 压缩，明显变小
    },
}


class Recorder:
    """后台线程 + requests 流式下载 FLV，断线自动重连续录（分片段），保存到 records/"""

    MAX_RETRIES = 3            # 连续重连失败上限，超过则停止
    RETRY_BACKOFF = (2, 5, 10)  # 重连间隔（秒），逐级退避，避免高频刷接口触发风控

    def __init__(self, reconnect_fetcher: Optional[Callable[[str], str]] = None,
                 repair_flv: bool = True):
        RECORD_DIR.mkdir(exist_ok=True)
        self._lock = threading.Lock()
        self._tasks = {}   # task_id -> task dict
        self._stops = {}   # task_id -> threading.Event
        self._active = {}  # task_id -> 当前活跃的 response，用于 stop 时及时中断阻塞中的下载
        self._seq = 0
        self._reconnect_fetcher = reconnect_fetcher  # 断线重连取流回调（返回新流地址）
        self.repair_flv = repair_flv  # 录制结束后自动修复 FLV 时长（仅 convert=off 时生效）

    @staticmethod
    def _sanitize_filename(s: str) -> str:
        """清理昵称/房间号中的文件系统非法字符，返回安全文件名片段。"""
        s = (s or "").strip()
        s = "".join("_" if c in '/\\:*?"<>|' else c for c in s)
        s = " ".join(s.split())          # 压缩连续空白为单空格
        s = s.replace(" ", "_")
        return s.strip("._") or "unknown"

    @staticmethod
    def _part_path(stem: str, part: int) -> str:
        name = f"{stem}.flv" if part == 1 else f"{stem}_p{part}.flv"
        return str(RECORD_DIR / name)

    def start(self, room_id: str, flv_url: str, meta: dict, convert: str = "off") -> dict:
        with self._lock:
            self._seq += 1
            task_id = f"{int(time.time())}_{self._seq}"
            stop = threading.Event()
            # 可读文件名：开始时间_主播昵称_房间号（同秒重名则追加序号兜底）
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            stem = f"{ts}_{self._sanitize_filename(meta.get('nickname'))}_{self._sanitize_filename(room_id)}"
            used = {t.get("stem") for t in self._tasks.values()}
            if stem in used:
                stem = f"{stem}_{self._seq}"
            task = {
                "id": task_id,
                "room_id": room_id,
                "stem": stem,
                "title": meta.get("title"),
                "nickname": meta.get("nickname"),
                "status": "recording",
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "stopped_at": None,
                "bytes": 0,
                "parts": [],       # 所有片段文件路径（首个即主文件）
                "reconnects": 0,   # 成功重连次数
                "convert": convert,                    # off / mp4 / h265
                "conv_status": "off" if convert == "off" else "pending",  # pending/running/done/failed/off
                "converted": [],                       # 转换后的文件路径
                "conv_error": None,
                # 录制结束后自动修复 FLV 时长（仅 convert=off 时生效）
                "repair_status": "pending" if (convert in (None, "off") and self.repair_flv) else "off",
                "repair_error": None,
                "error": None,
            }
            self._tasks[task_id] = task
            self._stops[task_id] = stop

        threading.Thread(target=self._run, args=(task_id, flv_url), daemon=True).start()
        return task

    def _download(self, url: str, filepath: str, stop: threading.Event, task: dict):
        """下载一段流到 filepath。返回 None 表示无异常（被 stop 或流自然结束），否则返回错误字符串。"""
        headers = {"User-Agent": UA, "Referer": REFERER}
        task_id = task["id"]
        r = None
        try:
            r = requests.get(url, stream=True, headers=headers, timeout=(10, 30))
            with self._lock:
                self._active[task_id] = r   # 登记活跃 response，供 stop() 主动关闭以即时中断
            r.raise_for_status()
            with open(filepath, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if stop.is_set():
                        break
                    if chunk:
                        f.write(chunk)
                        task["bytes"] += len(chunk)
            return None
        except Exception as e:  # noqa: BLE001
            return str(e)
        finally:
            if r is not None:
                with self._lock:
                    self._active.pop(task_id, None)
                r.close()

    def _run(self, task_id: str, flv_url: str):
        task = self._tasks[task_id]
        stop = self._stops[task_id]
        url = flv_url
        part = 0
        failures = 0
        last_err = None

        while not stop.is_set():
            part += 1
            filepath = self._part_path(task["stem"], part)
            task["parts"].append(filepath)
            task["status"] = "recording"
            err = self._download(url, filepath, stop, task)

            if stop.is_set():
                break

            # 流中断（异常或服务端断开），进入重连循环
            last_err = err or "流中断"
            task["status"] = "reconnecting"

            while not stop.is_set():
                failures += 1
                if failures > self.MAX_RETRIES:
                    task["error"] = f"流中断且连续重连 {self.MAX_RETRIES} 次失败，已停止（{last_err}）"
                    break
                delay = self.RETRY_BACKOFF[min(failures, len(self.RETRY_BACKOFF)) - 1]
                if stop.wait(delay):
                    break
                try:
                    if not self._reconnect_fetcher:
                        task["error"] = "未提供重连取流回调，停止录制"
                        break
                    url = self._reconnect_fetcher(task["room_id"])
                    task["reconnects"] += 1
                    failures = 0   # 重连成功，重置失败计数
                    break
                except StreamUnavailable as e:
                    task["error"] = str(e)
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = f"重连取流失败: {e}"
                    # 继续重连循环，带退避重试

            if task.get("error"):
                break

        with self._lock:
            task["status"] = "stopped"
            task["stopped_at"] = datetime.now().isoformat(timespec="seconds")

        if task.get("convert") not in (None, "off"):
            threading.Thread(target=self._convert, args=(task_id,), daemon=True).start()
        elif self.repair_flv:
            threading.Thread(target=self._repair_flv, args=(task_id,), daemon=True).start()

    def _convert(self, task_id: str):
        """录制结束后，用 ffmpeg 把各片段转成 MP4（off 则跳过）；成功后删除源 FLV。"""
        task = self._tasks[task_id]
        preset = task.get("convert") or "off"
        if preset == "off":
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            task["conv_status"] = "failed"
            task["conv_error"] = "未检测到 ffmpeg，无法转换。请安装 ffmpeg 并加入 PATH 后重试"
            return
        task["conv_status"] = "running"
        converted = []
        try:
            preset_cfg = CONVERT_PRESETS[preset]
            for i, src in enumerate(task["parts"], 1):
                dst = str(Path(src).with_suffix(".mp4"))
                cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                       *preset_cfg["input"], "-i", src, *preset_cfg["output"], dst]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0:
                    raise RuntimeError(f"片段#{i} 转换失败：{proc.stderr.strip()[:300]}")
                converted.append(dst)
            task["converted"] = converted
            task["conv_status"] = "done"
            # 转码成功，删除源 FLV 片段，只保留 MP4
            for src in task["parts"]:
                self._unlink_quiet(Path(src))
            task["parts"] = []
        except Exception as e:  # noqa: BLE001
            task["conv_status"] = "failed"
            task["conv_error"] = str(e)

    def _repair_flv(self, task_id: str):
        """录制结束后，用 -fflags +genpts 重封装各 FLV 片段，修复时长异常并替换原文件。"""
        task = self._tasks[task_id]
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            task["repair_status"] = "failed"
            task["repair_error"] = "未检测到 ffmpeg，跳过时长修复"
            return
        task["repair_status"] = "running"
        errors = []
        try:
            for i, src_path in enumerate(task["parts"], 1):
                src = Path(src_path)
                if not src.exists():
                    errors.append(f"片段#{i} 文件不存在")
                    continue
                tmp = src.with_name(src.name + ".repair.tmp")
                cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                       "-fflags", "+genpts", "-i", str(src),
                       "-c", "copy", "-f", "flv", str(tmp)]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0:
                    self._unlink_quiet(tmp)
                    errors.append(f"片段#{i} 修复失败：{proc.stderr.strip()[:200]}")
                    continue
                try:
                    os.replace(tmp, src)   # 原子替换，修复成功后原文件被新文件覆盖
                except OSError as e:
                    self._unlink_quiet(tmp)
                    errors.append(f"片段#{i} 替换失败：{e}")
                    continue
            if errors:
                task["repair_status"] = "failed"
                task["repair_error"] = "；".join(errors)[:500]
            else:
                task["repair_status"] = "done"
        except Exception as e:  # noqa: BLE001
            task["repair_status"] = "failed"
            task["repair_error"] = str(e)

    @staticmethod
    def _unlink_quiet(path: Path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def stop(self, task_id: str) -> bool:
        ev = self._stops.get(task_id)
        if not ev:
            return False
        ev.set()
        # 主动关闭活跃的流下载，让 iter_content 立即退出（否则最多要等读超时 30s）
        with self._lock:
            active = self._active.pop(task_id, None)
        if active is not None:
            try:
                active.close()
            except Exception:  # noqa: BLE001
                pass
        return True

    def list(self) -> list:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t["started_at"], reverse=True)
