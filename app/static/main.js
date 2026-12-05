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

  /* ---------- 编辑器插图 ---------- */
  $$("input[type=file][data-upload-purpose]").forEach(function (input) {
    input.addEventListener("change", function () {
      var file = input.files && input.files[0];
      if (!file) return;
      var purpose = input.getAttribute("data-upload-purpose");
      var targetSel = input.getAttribute("data-target");
      var textarea = targetSel ? $(targetSel) : null;
      var formData = new FormData();
      formData.append("file", file);
      formData.append("purpose", purpose);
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
      }).then(function () {
        window.location.reload();
      }).catch(function (err) {
        if (status) status.textContent = "创建失败：" + err.message;
      });
    });
  }
})();
