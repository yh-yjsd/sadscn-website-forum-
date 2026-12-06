/* 轻交互：深色模式、点赞、草稿自动保存、通知轮询、上传、代码卡片、举报对话框。 */
(function () {
  "use strict";

  var meta = document.querySelector('meta[name="csrf-token"]');
  var CSRF = meta ? meta.getAttribute("content") : "";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function postJSON(url, payload) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": CSRF },
      body: JSON.stringify(payload || {})
    }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    });
  }

  /* ---------- 深色模式 ---------- */
  var toggle = $("#theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var current = document.documentElement.dataset.theme;
      var isDark = current === "dark" ||
        (!current && window.matchMedia("(prefers-color-scheme: dark)").matches);
      var next = isDark ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("theme", next); } catch (e) {}
    });
  }

  /* ---------- 点赞 ---------- */
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-like]");
    if (!btn) return;
    event.preventDefault();
    var pid = btn.getAttribute("data-like");
    fetch("/api/post/" + pid + "/like", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": CSRF }
    }).then(function (res) { return res.json(); }).then(function (data) {
      var count = btn.querySelector(".like-count");
      if (count) count.textContent = data.count;
      btn.classList.toggle("liked", !!data.liked);
    }).catch(function () {});
  });

  /* ---------- 删除确认 ---------- */
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.matches("[data-confirm]") && !window.confirm(form.getAttribute("data-confirm"))) {
      event.preventDefault();
    }
  });

  /* ---------- 草稿自动保存（30s，仅本人可见） ---------- */
  var draftForm = $("#draft-form");
  if (draftForm) {
    var draftStatus = $("#draft-status");
    var draftId = draftForm.getAttribute("data-draft-id") || "";
    var saving = false;

    function saveDraft() {
      if (saving) return;
      var title = $("#title", draftForm);
      var content = $("#content", draftForm);
      var board = $("#board", draftForm);
      if (!title || !content) return;
      if (!title.value.trim() && !content.value.trim()) return;
      saving = true;
      postJSON("/api/draft", {
        id: draftId ? parseInt(draftId, 10) : null,
        board_id: board && board.value ? boardIdFromSlug(board.value) : null,
        title: title.value,
        content: content.value
      }).then(function (data) {
        if (data.id) {
          draftId = data.id;
          draftForm.setAttribute("data-draft-id", String(data.id));
          var hidden = $("#draft-id", draftForm);
          if (hidden) hidden.value = data.id;
        }
        if (draftStatus && data.saved_at) {
          draftStatus.textContent = "草稿已自动保存 " + data.saved_at;
        }
      }).catch(function () {
        if (draftStatus) draftStatus.textContent = "草稿保存失败";
      }).then(function () { saving = false; });
    }

    function boardIdFromSlug(slug) {
      var opt = $("#board option[value='" + slug + "']");
      return opt ? parseInt(opt.getAttribute("data-board-id"), 10) : null;
    }

    if (!draftId) { draftId = ""; }
    setInterval(saveDraft, 30000);
    window.addEventListener("beforeunload", function () { /* 浏览器内不做同步请求 */ });
  }

  /* ---------- 通知轮询 ---------- */
  var bell = $("#unread-badge");
  if (bell) {
    setInterval(function () {
      fetch("/api/notifications/unread", { credentials: "same-origin" })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (data.count > 0) {
            bell.textContent = data.count;
            bell.style.display = "";
          } else {
            bell.style.display = "none";
          }
        }).catch(function () {});
    }, 60000);
  }

  /* ---------- 通知点开标记已读 ---------- */
  $$("[data-notify-id]").forEach(function (link) {
    link.addEventListener("click", function () {
      var id = parseInt(link.getAttribute("data-notify-id"), 10);
      postJSON("/api/notifications/read", { ids: [id] }).catch(function () {});
    });
  });
  var readAll = $("#mark-all-read");
  if (readAll) {
    readAll.addEventListener("click", function (event) {
      event.preventDefault();
      postJSON("/api/notifications/read", { all: true }).then(function () {
        $$(".notify-item.unread").forEach(function (el) { el.classList.remove("unread"); });
        var badge = $("#unread-badge");
        if (badge) badge.style.display = "none";
      }).catch(function () {});
    });
  }

  /* ---------- 图片上传（含裁剪） ---------- */
  function uploadFile(input, file, options) {
    options = options || {};
    var purpose = input.getAttribute("data-upload-purpose");
    var targetSel = input.getAttribute("data-target");
    var textarea = targetSel ? $(targetSel) : null;
    var formData = new FormData();
    formData.append("file", file);
    formData.append("purpose", purpose);
    if (options.cropped) formData.append("cropped", "1");
    input.disabled = true;
    fetch("/api/upload", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": CSRF },
      body: formData
    }).then(function (res) {
      if (!res.ok) throw new Error("上传失败（HTTP " + res.status + "）");
      return res.json();
    }).then(function (data) {
      if (textarea) {
        var snippet = purpose === "file"
          ? "[" + file.name + "](" + data.url + ")"
          : "![图片](" + data.url + ")";
        var pos = textarea.selectionStart || textarea.value.length;
        textarea.value = textarea.value.slice(0, pos) + snippet + textarea.value.slice(pos);
      }
      var holder = input.closest(".upload-holder");
      if (holder) {
        var preview = holder.querySelector(".upload-preview");
        if (preview) {
          preview.src = data.url;
          preview.style.display = "inline-block";
        }
        var hidden = holder.querySelector("input[type=hidden]");
        if (hidden) hidden.value = data.id;
      }
    }).catch(function (err) {
      window.alert(err.message || "上传失败");
    }).then(function () {
      input.disabled = false;
      input.value = "";
    });
  }

  var cropModal = $("#crop-modal");
  var cropImg = $("#crop-image");
  var cropStage = $("#crop-stage");
  var cropSelection = $("#crop-selection");
  var cropState = null;
  var cropDrag = null;

  function closeCropper() {
    if (cropModal) cropModal.hidden = true;
    if (cropImg) cropImg.removeAttribute("src");
    cropState = null;
    cropDrag = null;
    if (cropSelection) cropSelection.hidden = true;
  }

  function openCropper(input, file) {
    if (!cropModal || !cropImg || !cropStage) { uploadFile(input, file); return; }
    cropState = { input: input, file: file, selection: null };
    var url = URL.createObjectURL(file);
    cropImg.onload = function () {
      var maxW = 560, maxH = 380;
      var ratio = Math.min(maxW / cropImg.naturalWidth, maxH / cropImg.naturalHeight, 1);
      cropImg.style.width = Math.round(cropImg.naturalWidth * ratio) + "px";
      cropImg.style.height = Math.round(cropImg.naturalHeight * ratio) + "px";
      cropStage.style.width = cropImg.style.width;
      cropStage.style.height = cropImg.style.height;
      cropSelection.hidden = true;
      cropModal.hidden = false;
    };
    cropImg.src = url;
  }

  function stagePoint(event) {
    var rect = cropStage.getBoundingClientRect();
    return {
      x: Math.min(Math.max(event.clientX - rect.left, 0), rect.width),
      y: Math.min(Math.max(event.clientY - rect.top, 0), rect.height)
    };
  }

  if (cropStage) {
    cropStage.addEventListener("pointerdown", function (event) {
      if (!cropState) return;
      event.preventDefault();
      cropDrag = stagePoint(event);
      cropSelection.hidden = false;
      cropSelection.style.left = cropDrag.x + "px";
      cropSelection.style.top = cropDrag.y + "px";
      cropSelection.style.width = "0px";
      cropSelection.style.height = "0px";
      try { cropStage.setPointerCapture(event.pointerId); } catch (e) {}
    });
    cropStage.addEventListener("pointermove", function (event) {
      if (!cropDrag) return;
      var now = stagePoint(event);
      var x = Math.min(cropDrag.x, now.x), y = Math.min(cropDrag.y, now.y);
      var w = Math.abs(now.x - cropDrag.x), h = Math.abs(now.y - cropDrag.y);
      cropSelection.style.left = x + "px";
      cropSelection.style.top = y + "px";
      cropSelection.style.width = w + "px";
      cropSelection.style.height = h + "px";
      cropState.selection = { x: x, y: y, w: w, h: h };
    });
    cropStage.addEventListener("pointerup", function () { cropDrag = null; });
    cropStage.addEventListener("pointercancel", function () { cropDrag = null; });

    var confirmBtn = $("#crop-confirm");
    if (confirmBtn) confirmBtn.addEventListener("click", function () {
      var state = cropState;
      if (!state) return;
      var sel = state.selection;
      if (!sel || sel.w < 8 || sel.h < 8) {
        window.alert("请先在图片上拖动框选要保留的区域");
        return;
      }
      var scale = cropImg.naturalWidth / cropImg.offsetWidth;
      var canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(sel.w * scale));
      canvas.height = Math.max(1, Math.round(sel.h * scale));
      canvas.getContext("2d").drawImage(
        cropImg,
        Math.round(sel.x * scale), Math.round(sel.y * scale),
        canvas.width, canvas.height,
        0, 0, canvas.width, canvas.height
      );
      canvas.toBlob(function (blob) {
        if (!blob) { window.alert("裁剪失败，请重试"); return; }
        var cropped = new File([blob], "crop.png", { type: "image/png" });
        var input = state.input;
        closeCropper();
        uploadFile(input, cropped, { cropped: true });
      }, "image/png");
    });

    var rotateBtn = $("#crop-rotate");
    if (rotateBtn) rotateBtn.addEventListener("click", function () {
      var state = cropState;
      if (!state || !cropImg.naturalWidth) return;
      var canvas = document.createElement("canvas");
      canvas.width = cropImg.naturalHeight;
      canvas.height = cropImg.naturalWidth;
      var ctx = canvas.getContext("2d");
      ctx.translate(canvas.width / 2, canvas.height / 2);
      ctx.rotate(Math.PI / 2);
      ctx.drawImage(cropImg, -cropImg.naturalWidth / 2, -cropImg.naturalHeight / 2);
      canvas.toBlob(function (blob) {
        if (!blob) return;
        var rotated = new File([blob], "rotated.png", { type: "image/png" });
        openCropper(state.input, rotated);
      }, "image/png");
    });

    var skipBtn = $("#crop-skip");
    if (skipBtn) skipBtn.addEventListener("click", function () {
      var state = cropState;
      if (!state) return;
      var input = state.input, file = state.file;
      closeCropper();
      uploadFile(input, file);
    });

    var cancelBtn = $("#crop-cancel");
    if (cancelBtn) cancelBtn.addEventListener("click", function () {
      var state = cropState;
      if (state && state.input) state.input.value = "";
      closeCropper();
    });
  }

  $$("input[type=file][data-upload-purpose]").forEach(function (input) {
    input.addEventListener("change", function () {
      var file = input.files && input.files[0];
      if (!file) return;
      openCropper(input, file);
    });
  });

  /* ---------- 举报对话框 ---------- */
  var reportDialog = $("#report-dialog");
  $$("[data-report]").forEach(function (btn) {
    btn.addEventListener("click", function (event) {
      event.preventDefault();
      if (!reportDialog) return;
      var parts = btn.getAttribute("data-report").split(":");
      $("#report-target-type").value = parts[0];
      $("#report-target-id").value = parts[1];
      $("#report-target-label").textContent = btn.getAttribute("data-report-label") || "";
      if (typeof reportDialog.showModal === "function") reportDialog.showModal();
      else reportDialog.setAttribute("open", "open");
    });
  });
  $$("[data-close-dialog]").forEach(function (btn) {
    btn.addEventListener("click", function (event) {
      event.preventDefault();
      var dlg = btn.closest("dialog");
      if (dlg) dlg.close();
    });
  });

  /* ---------- 代码卡片 ---------- */
  var cardForm = $("#codecard-form");
  if (cardForm) {
    cardForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var status = $("#codecard-status");
      if (status) status.textContent = "提交中…";
      postJSON("/api/codecard", {
        topic_id: parseInt(cardForm.getAttribute("data-topic-id"), 10),
        post_id: null,
        html: $("#cc-html").value,
        css: $("#cc-css").value,
        js: $("#cc-js").value
      }).then(function (data) {
        if (status) {
          status.textContent =
            "已创建卡片 #" + data.id + "：把 [[card:" + data.id + "]] 粘贴到正文任意位置即可内嵌（每帖最多 7 个）";
        }
      }).catch(function (err) {
        if (status) status.textContent = "创建失败：" + err.message;
      });
    });
  }
})();
