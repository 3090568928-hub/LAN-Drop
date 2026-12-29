(function () {
  "use strict";

  var pulledText = "";

  function byId(id) {
    return document.getElementById(id);
  }

  function formatBytes(bytes) {
    var val = Number(bytes) || 0;
    if (val < 1024) return val + " B";
    if (val < 1024 * 1024) return (val / 1024).toFixed(1) + " KB";
    return (val / (1024 * 1024)).toFixed(2) + " MB";
  }

  function setStatus(el, msg, kind) {
    el.textContent = msg || "";
    el.className = "status-line" + (kind ? " status-" + kind : "");
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    area.setSelectionRange(0, area.value.length);
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_err) {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
  }

  function copyToPhone(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () {
        return true;
      }).catch(function () {
        return fallbackCopy(text);
      });
    }
    return Promise.resolve(fallbackCopy(text));
  }

  function fetchJson(url, opts) {
    return fetch(url, Object.assign({ credentials: "same-origin" }, opts || {})).then(function (resp) {
      return resp.json().catch(function () {
        return { ok: false, error: "HTTP " + resp.status };
      }).then(function (data) {
        if (!resp.ok || data.ok === false) {
          throw new Error(data.error || ("HTTP " + resp.status));
        }
        return data;
      });
    });
  }

  function appendReceipt(item) {
    var box = byId("upload-receipts");
    var row = document.createElement("div");
    row.className = "list-item";

    var body = document.createElement("div");
    body.className = "list-body";

    var title = document.createElement("div");
    title.className = "list-title";
    title.textContent = item.filename;

    var sub = document.createElement("div");
    sub.className = "list-sub";
    sub.textContent = formatBytes(item.size) + " · sha256 " + String(item.sha256 || "").slice(0, 12);

    body.appendChild(title);
    body.appendChild(sub);

    var tag = document.createElement("span");
    tag.className = "badge badge-ok";
    tag.textContent = "已落盘";

    row.appendChild(body);
    row.appendChild(tag);
    box.insertBefore(row, box.firstChild);
  }

  function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    var btn = byId("btn-pick-files");
    var wrap = byId("upload-progress-wrap");
    var bar = byId("upload-progress-bar");
    var status = byId("upload-status");

    var formData = new FormData();
    var totalBytes = 0;
    for (var i = 0; i < fileList.length; i++) {
      formData.append("files", fileList[i], fileList[i].name);
      totalBytes += fileList[i].size || 0;
    }

    btn.disabled = true;
    wrap.classList.remove("is-hidden");
    bar.style.width = "0%";
    setStatus(status, "正在直投 " + fileList.length + " 个文件（" + formatBytes(totalBytes) + "）...", "");

    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload", true);
    xhr.withCredentials = true;

    xhr.upload.onprogress = function (ev) {
      if (ev.lengthComputable && ev.total > 0) {
        var pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
        bar.style.width = pct + "%";
        setStatus(status, "上传中 " + pct + "%（" + formatBytes(ev.loaded) + " / " + formatBytes(ev.total) + "）", "");
      }
    };

    xhr.onload = function () {
      btn.disabled = false;
      var payload = {};
      try {
        payload = JSON.parse(xhr.responseText || "{}");
      } catch (_err) {
        payload = { ok: false, error: "响应解析失败" };
      }
      if (xhr.status >= 200 && xhr.status < 300 && payload.ok) {
        bar.style.width = "100%";
        var saved = payload.saved || [];
        saved.slice().reverse().forEach(appendReceipt);
        setStatus(status, "直投成功 " + saved.length + " 个原图（已通过 SHA-256 校验）", "ok");
        refreshFiles();
      } else {
        setStatus(status, "上传失败: " + (payload.error || ("HTTP " + xhr.status)), "err");
      }
      byId("file-input").value = "";
    };

    xhr.onerror = function () {
      btn.disabled = false;
      setStatus(status, "网络中断，请确认手机与电脑仍在同一 Wi-Fi", "err");
      byId("file-input").value = "";
    };

    xhr.send(formData);
  }

  function renderFiles(files) {
    var list = byId("files-list");
    while (list.firstChild) list.removeChild(list.firstChild);

    if (!files.length) {
      var empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "暂时没有可下载文件。";
      list.appendChild(empty);
      return;
    }

    files.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "list-item";

      var body = document.createElement("div");
      body.className = "list-body";

      var title = document.createElement("div");
      title.className = "list-title";
      title.textContent = item.name;

      var sub = document.createElement("div");
      sub.className = "list-sub";
      var srcLabel = item.source === "share" ? "电脑推送" : "收件箱";
      sub.textContent = srcLabel + " · " + formatBytes(item.size) + " · " + item.mtime;

      body.appendChild(title);
      body.appendChild(sub);

      var dl = document.createElement("a");
      dl.className = "btn btn-sm btn-primary";
      dl.href = item.download_url;
      dl.setAttribute("download", item.name);
      dl.textContent = "原图下载";

      row.appendChild(body);
      row.appendChild(dl);
      list.appendChild(row);
    });
  }

  function refreshFiles() {
    var status = byId("files-status");
    return fetchJson("/api/files").then(function (data) {
      renderFiles(data.files || []);
      setStatus(status, "共 " + (data.files || []).length + " 个可下载文件", "ok");
    }).catch(function (err) {
      setStatus(status, "列表读取失败: " + err.message, "err");
    });
  }

  function refreshStatus() {
    return fetchJson("/api/status").then(function (data) {
      byId("mobile-limit").textContent = data.max_upload_mb + " MB / 张";
      byId("mobile-conn").textContent = "已连 " + data.port;
    }).catch(function () {
      byId("mobile-conn").textContent = "会话失效";
      byId("mobile-conn").className = "badge badge-warn";
    });
  }

  byId("btn-pick-files").addEventListener("click", function () {
    byId("file-input").click();
  });

  byId("file-input").addEventListener("change", function (ev) {
    uploadFiles(ev.target.files);
  });

  byId("btn-send-clip").addEventListener("click", function () {
    var text = byId("mobile-clip-input").value;
    var status = byId("mobile-clip-status");
    if (!text) {
      setStatus(status, "请先粘贴文字或链接", "warn");
      return;
    }
    var applyHost = byId("chk-apply-host").checked;
    fetchJson("/api/clipboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text, apply_to_host: applyHost, source: "phone" }),
    }).then(function (data) {
      var msg = data.applied ? "已发送到电脑并写入剪贴板" : "已发送到电脑历史记录";
      setStatus(status, msg, "ok");
    }).catch(function (err) {
      setStatus(status, "发送失败: " + err.message, "err");
    });
  });

  byId("btn-pull-host-clip").addEventListener("click", function () {
    var status = byId("mobile-clip-status");
    var preview = byId("pulled-clip-box");
    var actions = byId("pulled-clip-actions");
    fetchJson("/api/clipboard").then(function (data) {
      pulledText = data.current || "";
      if (!pulledText) {
        preview.classList.add("is-hidden");
        actions.classList.add("is-hidden");
        setStatus(status, "电脑剪贴板当前为空", "warn");
        return;
      }
      preview.textContent = pulledText;
      preview.classList.remove("is-hidden");
      actions.classList.remove("is-hidden");
      setStatus(status, "已拉取电脑剪贴板（" + pulledText.length + " 字符）", "ok");
    }).catch(function (err) {
      setStatus(status, "拉取失败: " + err.message, "err");
    });
  });

  byId("btn-copy-pulled").addEventListener("click", function () {
    var status = byId("mobile-clip-status");
    if (!pulledText) return;
    copyToPhone(pulledText).then(function (ok) {
      setStatus(status, ok ? "已复制到手机剪贴板" : "请长按上方文本框手动复制", ok ? "ok" : "warn");
    });
  });

  byId("btn-refresh-files").addEventListener("click", refreshFiles);

  refreshStatus();
  refreshFiles();
})();
