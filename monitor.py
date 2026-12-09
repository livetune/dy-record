"""
摸鱼直播 · 开播监控模块
独立于 server.py：后台线程每 MONITOR_INTERVAL 秒轮询一次目标直播间，
检测到开播即自动启动录制。监控房间号持久化到 monitor.txt。
"""
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

MONITOR_INTERVAL = 10 * 60  # 每 10 分钟检查一次

BASE_DIR = Path(__file__).parent
MONITOR_FILE = BASE_DIR / "monitor.txt"  # 监控房间号清单，每行一个（支持链接 / # 注释 / 空行）


class Monitor:
    def __init__(
        self,
        check_room: Callable[[str], dict],
        start_record: Callable[[dict], dict],
        is_room_recording: Callable[[str], bool],
        monitor_file: Optional[Path] = None,
        parse_room: Optional[Callable[[str], Optional[str]]] = None,
    ):
        self._lock = threading.Lock()
        self._targets = {}   # target_id -> target dict
        self._seq = 0
        self._stop = threading.Event()
        self._check_room = check_room          # 检查直播间，返回含 status 的 info
        self._start_record = start_record      # 开播时启动录制，返回 task
        self._is_room_recording = is_room_recording
        self._monitor_file = Path(monitor_file) if monitor_file else MONITOR_FILE
        self._parse_room = parse_room          # 解析文件每行 → 房间号（None 则整行视为房间号）
        self._load_from_file()
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    # ---------- 文件持久化 ----------
    def _load_from_file(self):
        if not self._monitor_file.exists():
            self._monitor_file.write_text(
                "# 监控房间号清单：每行一个直播间链接或房间号，# 开头为注释，空行忽略\n",
                encoding="utf-8",
            )
            return
        for rid in self._read_room_ids():
            self._add_target(rid, None)

    def _read_room_ids(self) -> list:
        if not self._monitor_file.exists():
            return []
        rooms = []
        for line in self._monitor_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            rid = self._parse_room(line) if self._parse_room else line
            if rid and rid not in rooms:
                rooms.append(rid)
        return rooms

    def _persist(self):
        with self._lock:
            ids = [t["room_id"] for t in self._targets.values()]
            seen = []
            for i in ids:
                if i not in seen:
                    seen.append(i)
            self._monitor_file.write_text(
                "\n".join(seen) + ("\n" if seen else ""), encoding="utf-8"
            )

    # ---------- 目标管理 ----------
    def _add_target(self, room_id: str, info: Optional[dict]) -> dict:
        info = info or {}
        with self._lock:
            for t in self._targets.values():
                if t["room_id"] == room_id:
                    return t
            self._seq += 1
            target = {
                "id": f"mon_{int(time.time())}_{self._seq}",
                "room_id": room_id,
                "nickname": info.get("nickname"),
                "title": info.get("title"),
                "live_status": None,
                "status": "waiting",           # waiting / recording / error
                "added_at": self._now(),
                "last_check": self._now(),
                "current_task_id": None,
                "record_count": 0,
                "error": None,
            }
            self._targets[target["id"]] = target
        return target

    def add(self, room_id: str, info: dict) -> dict:
        """添加监控目标；info 为解析出的直播间信息。已存在同房间则复用。"""
        target = self._add_target(room_id, info)
        self._persist()
        self._handle_info(target, info)        # 加入后立即判断一次，开播则立刻录
        return target

    def remove(self, target_id: str) -> bool:
        with self._lock:
            target = self._targets.pop(target_id, None)
        if target:
            self._persist()
            return True
        return False

    # ---------- 轮询 ----------
    def _loop(self):
        while not self._stop.is_set():
            self._check_all()
            self._stop.wait(MONITOR_INTERVAL)

    def _check_all(self):
        with self._lock:
            targets = list(self._targets.values())
        for t in targets:
            self._check_one(t)

    def _check_one(self, t: dict):
        try:
            info = self._check_room(t["room_id"])  # 网络调用放锁外
        except Exception as e:  # noqa: BLE001
            with self._lock:
                t["error"] = f"检查失败: {e}"
                t["last_check"] = self._now()
            return
        self._handle_info(t, info)

    def _handle_info(self, t: dict, info: dict):
        room_id = t["room_id"]
        live_status = info.get("status")
        with self._lock:
            t["last_check"] = self._now()
            t["error"] = None
            if info.get("nickname"):
                t["nickname"] = info["nickname"]
            if info.get("title"):
                t["title"] = info["title"]
            t["live_status"] = live_status

        if live_status != 2:
            with self._lock:
                t["status"] = "waiting"
                t["current_task_id"] = None
            return

        # 回调（recorder.list / recorder.start）放锁外，避免 monitor 锁嵌套 recorder 锁。
        # 录制任务存的是抖音返回的实际 room_id（info["room_id"]），而监控清单里可能是短链/别名，
        # 判断"是否已在录"必须以实际 room_id 为准，否则每次轮询都会误判未在录而重复启动录制。
        actual_room_id = info.get("room_id") or room_id
        if self._is_room_recording(actual_room_id):
            with self._lock:
                t["status"] = "recording"
            return
        try:
            task = self._start_record(info)
            with self._lock:
                t["current_task_id"] = task["id"]
                t["record_count"] += 1
                t["status"] = "recording"
        except Exception as e:  # noqa: BLE001
            with self._lock:
                t["status"] = "error"
                t["error"] = f"启动录制失败: {e}"

    def list(self) -> list:
        with self._lock:
            return sorted(self._targets.values(), key=lambda t: t["added_at"], reverse=True)
