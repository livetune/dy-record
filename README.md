# dy-record · 抖音直播录制服务

独立的抖音直播录制项目：取流 + 录制 + 开播监控 + 视频库管理。启动后访问 http://localhost:8001 。

## 功能特性

- 一键录制：粘贴直播间链接 / 房间号 / 分享文案即可开始录制
- 分享短链解析：`v.douyin.com/xxx` 自动展开为长房间号（web_rid）
- 开播监控：每 10 分钟检查一次，开播自动录播
- 关注主播：加载正在直播的关注列表，一键录制
- 视频库：列表 / 播放 / 删除，按主播分组、完整显示文件名
- 片段合并：同一天同一主播的多个片段手动合并成一个 MP4
- 录播历史：自动记录录播过的主播昵称与长房间号
- 转码：录制结束可转 MP4 / H.265（需 ffmpeg）
- 断线重连：直播流中断自动重连

## 环境要求

- Python 3.9+
- ffmpeg（可选：转 MP4 / 合并片段时需要，需加入 PATH）

## 快速开始

```bash
# 一键启动（首次自动 pip install 依赖）
./start.sh

# 或手动启动
pip install -r requirements.txt
python server.py
```

> Windows 下用 Git Bash 或 WSL 运行 `start.sh`；也可直接执行 `python server.py`。

启动后浏览器访问 http://localhost:8001 。

## Cookie 配置

录制需要抖音登录态 Cookie，否则取流会失败（提示未登录）。

1. 浏览器登录 https://live.douyin.com/
2. `F12` → Network（网络）→ 刷新页面 → 任选一个请求 → Request Headers 里复制完整 `Cookie`
3. 粘贴到项目根目录 `cookie.txt`（一行），重启服务

> 注意：Cookie 必须包含 `sessionid` 字段（httpOnly），用控制台 `document.cookie` 复制会缺少该字段，导致取流返回“未登录”。

## 使用说明

- 开始录制：粘贴直播间链接 / 房间号 / 分享文案（含短链），回车或点「开始录制」
- 关注主播：点「加载」获取正在直播的关注列表，选择后录制
- 开播监控：粘贴链接点「开始监控」，开播后自动录制
- 视频库：支持播放、删除、按主播分组；「合并片段」合并当天同一主播的片段
- 录播历史：自动记录录播过的主播和长房间号，可点击复制房间号或一键填入录制

## 项目结构

```
dy-record/
├── server.py       # FastAPI 服务（接口 + 取流 + 合并 + 历史）
├── recorder.py     # 录制器（FLV 下载 / 断线重连 / 转码）
├── monitor.py      # 开播监控
├── record.html/js  # 录制管理页
├── player.html/js  # 视频播放页
├── start.sh        # 一键启动
├── cookie.txt      # 抖音 Cookie（需自行配置，不提交）
├── history.json    # 录播历史（运行时生成，不提交）
└── records/        # 录播产物目录
```

## 接口一览

- `POST /api/record/start` 开始录制；`POST /api/record/stop` 停止；`GET /api/record/list` 任务列表
- `POST /api/monitor/start` / `POST /api/monitor/stop` / `GET /api/monitor/list` 开播监控
- `GET /api/following` 正在直播的关注主播
- `GET /api/videos` / `GET /api/videos/stream` / `DELETE /api/videos` 视频库
- `POST /api/videos/merge` 合并片段
- `GET /api/history` / `DELETE /api/history` 录播历史

## 注意事项

- `cookie.txt`、`history.json`、`records/` 等本地数据不提交 Git（见 `.gitignore`）
- 监控目标与录制任务为内存态，重启后清空；视频库与录播历史为磁盘持久化
- FLV 在线播放依赖 CDN 的 flv.js，离线环境建议转 MP4 后播放
