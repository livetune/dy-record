"use strict";

const $ = (id) => document.getElementById(id);
const title = $("title");
const video = $("video");
const tip = $("tip");

const params = new URLSearchParams(location.search);
const name = params.get("name") || "";

function showTip(text) {
  tip.textContent = text;
  tip.style.display = "block";
}

if (!name) {
  showTip("缺少视频文件名，请从录制管理页进入。");
} else {
  title.textContent = name;
  const streamUrl = "/api/videos/stream?name=" + encodeURIComponent(name);
  const ext = (name.split(".").pop() || "").toLowerCase();

  if (ext === "mp4") {
    video.src = streamUrl;
  } else if (ext === "flv") {
    // FLV 需借助 flv.js 播放（浏览器原生不支持 FLV 容器）
    if (window.flvjs && window.flvjs.isSupported()) {
      const player = window.flvjs.createPlayer({
        type: "flv",
        url: streamUrl,
        isLive: false,
      });
      player.attachMediaElement(video);
      player.load();
      player.play();
    } else {
      video.style.display = "none";
      showTip("该文件为 FLV 格式，浏览器无法直接播放（flv.js 未加载或不受支持）。请回到录制管理页将其转换为 MP4 后再播放。");
    }
  } else {
    video.src = streamUrl;
  }
}
