"""
批量把 records/ 下的 .flv 无损转封装为 .mp4，并修复抖音直播流时间戳导致的时长异常。
转换成功后自动删除源 .flv 文件。

用法：
    python convert_to_mp4.py            # 跳过已存在的同名 .mp4
    python convert_to_mp4.py --force    # 覆盖已存在的 .mp4
"""
import argparse
import subprocess
import sys
from pathlib import Path

from recorder import RECORD_DIR, find_ffmpeg


def convert_one(ffmpeg: str, src: Path, dst: Path) -> None:
    """把单个 FLV 转成 MP4；失败抛 RuntimeError。"""
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-fflags", "+genpts", "-i", str(src),
        "-c", "copy", "-movflags", "+faststart", str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:300])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true",
                        help="覆盖已存在的同名 .mp4")
    args = parser.parse_args()

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("未检测到 ffmpeg，请先安装 ffmpeg 并加入 PATH", file=sys.stderr)
        return 1

    flvs = sorted(RECORD_DIR.glob("*.flv"))
    if not flvs:
        print(f"{RECORD_DIR} 下没有 .flv 文件")
        return 0

    done = skipped = failed = 0
    for flv in flvs:
        dst = flv.with_suffix(".mp4")
        if dst.exists() and not args.force:
            print(f"[跳过] 已存在 {dst.name}")
            skipped += 1
            continue
        try:
            convert_one(ffmpeg, flv, dst)
            flv.unlink(missing_ok=True)
            print(f"[完成] {flv.name} -> {dst.name}（源文件已删除）")
            done += 1
        except Exception as e:  # noqa: BLE001
            print(f"[失败] {flv.name}: {e}", file=sys.stderr)
            failed += 1

    print(f"\n完成 {done} 个，跳过 {skipped} 个，失败 {failed} 个")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
