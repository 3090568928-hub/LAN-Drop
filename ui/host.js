(function () {
  "use strict";

  var pairUrlValue = "";
  var showPairUrl = false;
  var serviceStopped = false;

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

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () {
        return true;
      }).catch(function () {
        return fallbackCopy(text);
      });
    }
    return Promise.resolve(fallbackCopy(text));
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
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_err) {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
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

  function renderQrSvg(svgMarkup) {
    var frame = byId("qr-frame");
    while (frame.firstChild) frame.removeChild(frame.firstChild);
    var parser = new DOMParser();
    var doc = parser.parseFromString(svgMarkup, "image/svg+xml");
    var svgNode = doc.documentElement;
    if (svgNode && svgNode.nodeName.toLowerCase() === "svg") {
      frame.appendChild(document.importNode(svgNode, true));
    } else {
      var hint = document.createElement("div");
      hint.className = "empty-hint";
      hint.textContent = "二维码渲染失败";
      frame.appendChild(hint);
    }
  }

  function renderPairUrlBox() {
    var box = byId("pair-url-box");
    var btn = byId("btn-toggle-url");
    if (!pairUrlValue) {
      box.textContent = "-";
      return;
    }
    if (showPairUrl) {
      box.textContent = pairUrlValue;
      btn.textContent = "隐藏链接";
    } else {
      var masked = pairUrlValue.replace(/([?&]t=).+$/, "$1••••••••");
      box.textContent = masked;
      btn.textContent = "显示链接";
    }
  }

  function renderUploads(uploads) {
    var grid = byId("upload-grid");
    var count = byId("badge-upload-count");
    count.textContent = uploads.length + " 张";
    while (grid.firstChild) grid.removeChild(grid.firstChild);

    if (!uploads.length) {
      var empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "暂无新上传文件，手机扫码选择原图即可直投。";
      grid.appendChild(empty);
      return;
    }

    uploads.forEach(function (item) {
      var card = document.createElement("div");
      card.className = "thumb-card";

      var media = document.createElement("div");
      media.className = "thumb-media";
      if (item.is_image) {
        var img = document.createElement("img");
        img.src = item.download_url + "?inline=1";
        img.alt = item.filename;
        img.loading = "lazy";
        media.appendChild(img);
      } else {
        var rawTag = document.createElement("div");
        rawTag.className = "thumb-raw";
        rawTag.textContent = (item.ext || "RAW").replace(".", "").toUpperCase();
        media.appendChild(rawTag);
      }

      var meta = document.createElement("div");
      meta.className = "thumb-meta";

      var nameEl = document.createElement("div");
      nameEl.className = "thumb-name";
      nameEl.title = item.rel_path || item.filename;
      nameEl.textContent = item.filename;

      var infoEl = document.createElement("div");
      infoEl.className = "thumb-sub";
      infoEl.textContent = formatBytes(item.size) + " · " + (item.date_dir || "");

      var hashEl = document.createElement("div");
      hashEl.className = "thumb-sub";
      hashEl.textContent = "sha256: " + String(item.sha256 || "").slice(0, 12);

      var dlLink = document.createElement("a");
      dlLink.className = "btn btn-sm";
      dlLink.style.marginTop = "4px";
      dlLink.href = item.download_url;
      dlLink.textContent = "下载原图";

      meta.appendChild(nameEl);
      meta.appendChild(infoEl);
      meta.appendChild(hashEl);
      meta.appendChild(dlLink);
      card.appendChild(media);
      card.appendChild(meta);
      grid.appendChild(card);
    });
  }

  function renderClipboardHistory(history) {
    var box = byId("clip-history");
    while (box.firstChild) box.removeChild(box.firstChild);
    if (!history.length) {
      var empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "暂无剪贴板同步记录。";
      box.appendChild(empty);
      return;
    }

    history.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "list-item";

      var body = document.createElement("div");
      body.className = "list-body";

      var title = document.createElement("div");
      title.className = "list-title";
      title.textContent = item.text.length > 140 ? item.text.slice(0, 140) + "…" : item.text;

      var sub = document.createElement("div");
      sub.className = "list-sub";
      sub.textContent =
        (item.source === "host" ? "电脑" : "手机") +
        " · " +
        item.length +
        " 字符 · " +
        item.created_at +
        (item.applied ? " · 已写入本机" : " · 仅存历史");

      body.appendChild(title);
      body.appendChild(sub);

      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm";
      btn.textContent = "写回剪贴板";
      btn.addEventListener("click", function () {
        fetchJson("/api/clipboard/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: item.id }),
        }).then(function () {
          setStatus(byId("clip-status"), "已写回本机剪贴板", "ok");
          return refreshClipboard(false);
        }).catch(function (err) {
          setStatus(byId("clip-status"), "写回失败: " + err.message, "err");
        });
      });

      row.appendChild(body);
      row.appendChild(btn);
      box.appendChild(row);
    });
  }

  function renderShares(files) {
    var shares = files.filter(function (f) { return f.source === "share"; });
    byId("badge-share-count").textContent = shares.length + " 项分享";
    var list = byId("share-list");
    while (list.firstChild) list.removeChild(list.firstChild);

    if (!shares.length) {
      var empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "暂无手动添加的分享文件。";
      list.appendChild(empty);
      return;
    }

    shares.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "list-item";

      var body = document.createElement("div");
      body.className = "list-body";

      var title = document.createElement("div");
      title.className = "list-title";
      title.textContent = item.name;

      var sub = document.createElement("div");
      sub.className = "list-sub";
      sub.textContent = formatBytes(item.size) + " · " + item.mtime;

      body.appendChild(title);
      body.appendChild(sub);

      var actions = document.createElement("div");
      actions.className = "row";

      var dl = document.createElement("a");
      dl.className = "btn btn-sm";
      dl.href = item.download_url;
      dl.textContent = "下载";

      var rm = document.createElement("button");
      rm.type = "button";
      rm.className = "btn btn-sm btn-danger";
      rm.textContent = "移除";
      rm.addEventListener("click", function () {
        fetchJson("/api/shares/remove", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: item.id }),
        }).then(function () {
          setStatus(byId("share-status"), "已移除分享项", "ok");
          return refreshFiles();
        }).catch(function (err) {
          setStatus(byId("share-status"), "移除失败: " + err.message, "err");
        });
      });

      actions.appendChild(dl);
      actions.appendChild(rm);
      row.appendChild(body);
      row.appendChild(actions);
      list.appendChild(row);
    });
  }

  function refreshHostInfo() {
    return fetchJson("/api/host-info").then(function (data) {
      pairUrlValue = data.pair_url || "";
      byId("badge-port").textContent = "端口 " + data.port;
      byId("badge-ip").textContent = "LAN " + data.lan_ip;
      byId("badge-limit").textContent = data.max_upload_mb + " MB / 张";
      byId("inbox-dir-box").textContent = data.inbox_dir || "-";
      renderQrSvg(data.qr_svg || "");
      renderPairUrlBox();
      renderUploads(data.uploads || []);
    });
  }

  function refreshClipboard(fillInput) {
    return fetchJson("/api/clipboard").then(function (data) {
      if (fillInput) {
        byId("host-clip-input").value = data.current || "";
      }
      renderClipboardHistory(data.history || []);
      return data;
    });
  }

  function refreshFiles() {
    return fetchJson("/api/files").then(function (data) {
      renderShares(data.files || []);
    });
  }

  function refreshAll() {
    if (serviceStopped) return;
    setStatus(byId("host-status"), "正在刷新...", "");
    Promise.all([refreshHostInfo(), refreshClipboard(false), refreshFiles()])
      .then(function () {
        setStatus(byId("host-status"), "已同步最新状态", "ok");
      })
      .catch(function (err) {
        setStatus(byId("host-status"), "刷新失败: " + err.message, "err");
      });
  }

  byId("btn-refresh").addEventListener("click", refreshAll);

  byId("btn-toggle-url").addEventListener("click", function () {
    showPairUrl = !showPairUrl;
    renderPairUrlBox();
  });

  byId("btn-copy-url").addEventListener("click", function () {
    if (!pairUrlValue) return;
    copyText(pairUrlValue).then(function (ok) {
      setStatus(byId("host-status"), ok ? "配对链接已复制" : "复制失败，请点击显示链接手动复制", ok ? "ok" : "warn");
    });
  });

  byId("btn-pull-clip").addEventListener("click", function () {
    refreshClipboard(true).then(function (data) {
      var len = (data.current || "").length;
      setStatus(byId("clip-status"), "已读取本机剪贴板（" + len + " 字符）", "ok");
    }).catch(function (err) {
      setStatus(byId("clip-status"), "读取失败: " + err.message, "err");
    });
  });

  byId("btn-push-clip").addEventListener("click", function () {
    var text = byId("host-clip-input").value;
    if (!text) {
      setStatus(byId("clip-status"), "请输入要同步的文字", "warn");
      return;
    }
    fetchJson("/api/clipboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text, apply_to_host: true, source: "host" }),
    }).then(function () {
      setStatus(byId("clip-status"), "已写入本机剪贴板并加入同步历史", "ok");
      return refreshClipboard(false);
    }).catch(function (err) {
      setStatus(byId("clip-status"), "推送失败: " + err.message, "err");
    });
  });

  byId("btn-add-share").addEventListener("click", function () {
    var input = byId("share-path-input");
    var pathVal = input.value.trim();
    if (!pathVal) {
      setStatus(byId("share-status"), "请输入本机文件完整路径", "warn");
      return;
    }
    fetchJson("/api/shares/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: pathVal }),
    }).then(function (data) {
      input.value = "";
      setStatus(byId("share-status"), "已加入手机下载列表: " + data.file.name, "ok");
      return refreshFiles();
    }).catch(function (err) {
      setStatus(byId("share-status"), "添加失败: " + err.message, "err");
    });
  });

  byId("btn-shutdown").addEventListener("click", function () {
    if (serviceStopped) return;
    var btn = byId("btn-shutdown");
    btn.disabled = true;
    fetchJson("/api/shutdown", { method: "POST" }).then(function () {
      serviceStopped = true;
      byId("shutdown-banner").classList.remove("is-hidden");
      byId("btn-refresh").disabled = true;
      setStatus(byId("host-status"), "服务已停止监听", "warn");
    }).catch(function (err) {
      btn.disabled = false;
      setStatus(byId("host-status"), "关闭失败: " + err.message, "err");
    });
  });

  refreshAll();
})();
