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

  /* ---------- 主题：跟随系统 / 浅色 / 深色 三态 ---------- */
  var THEME_KEY = "theme";
  var THEME_LABELS = { auto: "跟随系统", light: "浅色", dark: "深色" };
  var THEME_ORDER = ["auto", "light", "dark"];
  var schemeQuery = window.matchMedia
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;

  function readThemeMode() {
    var saved = null;
    try { saved = localStorage.getItem(THEME_KEY); } catch (e) {}
    return saved === "light" || saved === "dark" ? saved : "auto";
  }

  function updateThemeUi(mode) {
    var label = THEME_LABELS[mode] || THEME_LABELS.auto;
    var toggle = $("#theme-toggle");
    if (toggle) {
      var text = "主题：" + label + "（点击切换）";
      toggle.title = text;
      toggle.setAttribute("aria-label", text);
      toggle.setAttribute("data-theme-mode", mode);
    }
    var current = $("#theme-current-label");
    if (current) current.textContent = label;
    $$("[data-theme-set]").forEach(function (btn) {
      var active = btn.getAttribute("data-theme-set") === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function applyTheme(mode, persist) {
    if (mode !== "light" && mode !== "dark") mode = "auto";
    var root = document.documentElement;
    /* auto 时移除 data-theme，让 CSS 的 prefers-color-scheme 生效；
       light/dark 时用 html[data-theme] 覆盖系统偏好。 */
    if (mode === "auto") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", mode);
    root.setAttribute("data-theme-mode", mode);
    if (persist) {
      try { localStorage.setItem(THEME_KEY, mode); } catch (e) {}
    }
    updateThemeUi(mode);
  }

  // 首屏内联脚本已提前设置 data-theme，这里同步按钮文案与设置页控件。
  applyTheme(readThemeMode(), false);

  var toggle = $("#theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = THEME_ORDER[(THEME_ORDER.indexOf(readThemeMode()) + 1) % THEME_ORDER.length];
      applyTheme(next, true);
    });
  }

  $$("[data-theme-set]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      applyTheme(btn.getAttribute("data-theme-set"), true);
    });
  });

  // auto 时监听系统深浅色变化，实时同步（CSS 媒体查询本身也会即时生效）。
  if (schemeQuery) {
    var onSchemeChange = function () {
      if (readThemeMode() === "auto") applyTheme("auto", false);
    };
    if (typeof schemeQuery.addEventListener === "function") {
      schemeQuery.addEventListener("change", onSchemeChange);
    } else if (typeof schemeQuery.addListener === "function") {
      schemeQuery.addListener(onSchemeChange);  // 旧版 Safari / 旧内核兜底
    }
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
        var snippet;
        if (purpose === "file") {
          var safeName = (file.name || "附件").replace(/[\[\]()]/g, "_").replace(/\s+/g, " ");
          snippet = "[" + safeName + "](" + data.url + ")";
        } else {
          snippet = "![图片](" + data.url + ")";
        }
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
      // 非图片（附件）跳过裁剪，直接上传
      if (!file.type || file.type.indexOf("image/") !== 0) {
        uploadFile(input, file);
        return;
      }
      openCropper(input, file);
    });
  });

  /* ---------- 色值输入规范化（#RGB / #RRGGBB） ---------- */
  function normalizeHex(value) {
    var raw = (value || "").replace(/\s+/g, "");
    if (!raw) return "";
    if (raw.charAt(0) !== "#") raw = "#" + raw;
    if (!/^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$/.test(raw)) return null;
    if (raw.length === 4) {
      raw = "#" + raw.charAt(1) + raw.charAt(1) +
        raw.charAt(2) + raw.charAt(2) + raw.charAt(3) + raw.charAt(3);
    }
    return raw.toUpperCase();
  }

  function setHexHint(input, message) {
    var row = input.closest(".form-row") || input.parentNode;
    var hint = row ? row.querySelector("[data-hex-hint]") : null;
    if (!hint) return;
    hint.textContent = message || "";
    hint.classList.toggle("hint-error", !!message);
  }

  function markHexInvalid(input, invalid) {
    if (invalid) {
      input.setAttribute("aria-invalid", "true");
      input.classList.add("input-invalid");
    } else {
      input.removeAttribute("aria-invalid");
      input.classList.remove("input-invalid");
    }
  }

  var hexInputs = $$("input[data-hex-input]");
  hexInputs.forEach(function (input) {
    input.addEventListener("blur", function () {
      if (!input.value.trim()) {
        input.value = "";
        markHexInvalid(input, false);
        setHexHint(input, "");
        return;
      }
      var normalized = normalizeHex(input.value);
      if (normalized === null) {
        // 非法值不覆盖，保留用户输入并提示
        markHexInvalid(input, true);
        setHexHint(input, "格式不正确：请填 3 位或 6 位十六进制，如 #1E90FF");
        return;
      }
      input.value = normalized;
      markHexInvalid(input, false);
      setHexHint(input, "");
    });
    input.addEventListener("input", function () {
      if (input.classList.contains("input-invalid")) {
        markHexInvalid(input, false);
        setHexHint(input, "");
      }
    });
  });

  var hexForm = hexInputs.length ? hexInputs[0].closest("form") : null;
  if (hexForm) {
    hexForm.addEventListener("submit", function (event) {
      var invalid = null;
      hexInputs.forEach(function (input) {
        if (!hexForm.contains(input)) return;
        var normalized = normalizeHex(input.value);
        if (normalized === null) {
          if (!invalid) invalid = input;
          markHexInvalid(input, true);
          setHexHint(input, "格式不正确：请填 3 位或 6 位十六进制，如 #1E90FF");
        } else {
          input.value = normalized;
        }
      });
      if (invalid) {
        event.preventDefault();
        invalid.focus();
      }
    });
  }

  /* ---------- 从本地图片取色（纯前端，不上传） ---------- */
  var MAX_PALETTE = 10;   // 主色板最多 10 色（8~12 之间）
  var MAX_MONET = 8;      // 莫奈取色最多 8 色

  function rgbToHex(r, g, b) {
    function h(n) {
      var s = Math.max(0, Math.min(255, Math.round(n))).toString(16).toUpperCase();
      return s.length === 1 ? "0" + s : s;
    }
    return "#" + h(r) + h(g) + h(b);
  }

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    var max = Math.max(r, g, b), min = Math.min(r, g, b);
    var l = (max + min) / 2;
    var h = 0, s = 0;
    if (max !== min) {
      var d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
      else if (max === g) h = ((b - r) / d + 2) / 6;
      else h = ((r - g) / d + 4) / 6;
    }
    return [h, s, l];
  }

  function colorDistance(a, b) {
    var dr = a.r - b.r, dg = a.g - b.g, db = a.b - b.b;
    return Math.sqrt(dr * dr + dg * dg + db * db);
  }

  // 按出现频次取主色，并去掉视觉上过近的颜色
  function dedupeColors(colors, limit, minDistance) {
    var picked = [];
    var i, j, c, close;
    for (i = 0; i < colors.length && picked.length < limit; i++) {
      c = colors[i];
      close = false;
      for (j = 0; j < picked.length; j++) {
        if (colorDistance(c, picked[j]) < minDistance) { close = true; break; }
      }
      if (!close) picked.push(c);
    }
    // 去重太狠导致数量不足时，用更小阈值补齐
    for (i = 0; i < colors.length && picked.length < limit; i++) {
      c = colors[i];
      close = false;
      for (j = 0; j < picked.length; j++) {
        if (colorDistance(c, picked[j]) < 12) { close = true; break; }
      }
      if (!close) picked.push(c);
    }
    return picked.map(function (item) { return rgbToHex(item.r, item.g, item.b); });
  }

  // 直方图分桶（每通道 4 bit，共 4096 桶），按桶内像素数排序取主色
  function buildMainPalette(data) {
    var bins = {};
    var order = [];
    var i, r, g, b, key, bin;
    for (i = 0; i + 3 < data.length; i += 4) {
      if (data[i + 3] < 128) continue;
      r = data[i]; g = data[i + 1]; b = data[i + 2];
      key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
      bin = bins[key];
      if (!bin) {
        bin = bins[key] = { r: 0, g: 0, b: 0, n: 0 };
        order.push(key);
      }
      bin.r += r; bin.g += g; bin.b += b; bin.n += 1;
    }
    var colors = order.map(function (k) {
      var it = bins[k];
      return { r: it.r / it.n, g: it.g / it.n, b: it.b / it.n, n: it.n };
    }).sort(function (x, y) { return y.n - x.n; });
    return dedupeColors(colors, MAX_PALETTE, 42);
  }

  // 莫奈取色：筛掉过艳/过暗/过亮的像素，按「中间明度 + 中低饱和」加权排序
  function buildMonetPalette(data) {
    var bins = {};
    var order = [];
    var i, hsl, h, s, l, hueBin, lightBin, key, bin, soft, calm;
    for (i = 0; i + 3 < data.length; i += 4) {
      if (data[i + 3] < 128) continue;
      hsl = rgbToHsl(data[i], data[i + 1], data[i + 2]);
      h = hsl[0]; s = hsl[1]; l = hsl[2];
      if (s > 0.68) continue;               // 太艳
      if (l < 0.30 || l > 0.78) continue;   // 太暗或太亮
      hueBin = Math.round(h * 12) % 12;
      lightBin = Math.max(0, Math.min(3, Math.round((l - 0.30) / 0.12)));
      key = hueBin + ":" + lightBin;
      bin = bins[key];
      if (!bin) {
        bin = bins[key] = { r: 0, g: 0, b: 0, n: 0, score: 0 };
        order.push(key);
      }
      bin.r += data[i]; bin.g += data[i + 1]; bin.b += data[i + 2]; bin.n += 1;
      soft = 1 - Math.abs(l - 0.55) / 0.30;                 // 中间明度得分
      calm = 1 - Math.abs(s - 0.30) / 0.45;                 // 中低饱和得分
      bin.score += Math.max(0.12, soft) * Math.max(0.12, calm);
    }
    var colors = order.map(function (k) {
      var it = bins[k];
      return { r: it.r / it.n, g: it.g / it.n, b: it.b / it.n, score: it.score };
    }).sort(function (x, y) { return y.score - x.score; });
    return dedupeColors(colors, MAX_MONET, 28);
  }

  // 读取图片 → 缩小到 ≤180px 画到 canvas → 取像素（全程本地，无上传）
  function loadImagePixels(file, done, fail) {
    var objectUrl = URL.createObjectURL(file);
    var img = new Image();
    img.onload = function () {
      try {
        var maxSide = 180;
        var scale = Math.min(maxSide / img.naturalWidth, maxSide / img.naturalHeight, 1);
        var w = Math.max(1, Math.round(img.naturalWidth * scale));
        var h = Math.max(1, Math.round(img.naturalHeight * scale));
        var canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        var ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);
        done(ctx.getImageData(0, 0, w, h).data);
      } catch (err) {
        fail(err);
      } finally {
        URL.revokeObjectURL(objectUrl);
      }
    };
    img.onerror = function () {
      URL.revokeObjectURL(objectUrl);
      fail(new Error("图片无法读取"));
    };
    img.src = objectUrl;
  }

  function fireInputEvent(el, type) {
    var evt;
    try {
      evt = new Event(type, { bubbles: true });
    } catch (e) {
      evt = document.createEvent("Event");
      evt.initEvent(type, true, false);
    }
    el.dispatchEvent(evt);
  }

  function renderPalette(paletteEl, statusEl, input, colors, mode) {
    if (!paletteEl) return;
    paletteEl.innerHTML = "";
    var monet = mode === "monet";
    if (!colors.length) {
      paletteEl.hidden = true;
      if (statusEl) statusEl.textContent = "这张图里没找到合适的颜色，换一张试试";
      return;
    }
    colors.forEach(function (hex) {
      var swatch = document.createElement("button");
      swatch.type = "button";
      swatch.className = "color-swatch";
      swatch.style.backgroundColor = hex;
      swatch.title = hex + "（点击填入）";
      swatch.setAttribute("aria-label", "使用颜色 " + hex);
      swatch.addEventListener("click", function () {
        if (!input) return;
        input.value = hex;
        fireInputEvent(input, "input");
        fireInputEvent(input, "change");
        markHexInvalid(input, false);
        setHexHint(input, "");
        if (statusEl) statusEl.textContent = "已填入 " + hex + (monet ? "（莫奈色）" : "");
        input.focus();
      });
      paletteEl.appendChild(swatch);
    });
    paletteEl.hidden = false;
    if (statusEl) {
      statusEl.textContent = "已提取 " + colors.length + " 色，点色块填入" + (monet ? "（莫奈色）" : "");
    }
  }

  $$("[data-color-picker]").forEach(function (picker) {
    var targetSel = picker.getAttribute("data-target");
    var target = targetSel ? document.querySelector(targetSel) : null;
    var fileInput = picker.querySelector(".color-picker-file");
    var trigger = picker.querySelector("[data-color-picker-trigger]");
    var paletteEl = picker.querySelector("[data-color-palette]");
    var statusEl = picker.querySelector("[data-color-picker-status]");
    var monetBtn = picker.querySelector("[data-monet-palette]");
    var pixels = null;

    function loadFile(file) {
      if (!file) return;
      if (file.type && !/^image\//.test(file.type)) {
        if (statusEl) statusEl.textContent = "请选择图片文件";
        return;
      }
      if (statusEl) statusEl.textContent = "正在分析图片…";
      loadImagePixels(file, function (data) {
        pixels = data;
        renderPalette(paletteEl, statusEl, target, buildMainPalette(data), "main");
      }, function () {
        pixels = null;
        if (statusEl) statusEl.textContent = "图片读取失败，请换一张试试";
      });
    }

    if (trigger && fileInput) {
      trigger.addEventListener("click", function () {
        fileInput.click();
      });
    }

    if (fileInput) {
      fileInput.addEventListener("change", function () {
        var file = fileInput.files && fileInput.files[0];
        loadFile(file);
        try { fileInput.value = ""; } catch (e) {}
      });
    }

    if (monetBtn) {
      monetBtn.addEventListener("click", function () {
        if (!pixels) {
          if (statusEl) statusEl.textContent = "请先选择一张图片，再点「莫奈取色」";
          return;
        }
        renderPalette(paletteEl, statusEl, target, buildMonetPalette(pixels), "monet");
      });
    }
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

  /* ---------- 标签页图标随活跃度切换 ---------- */
  (function () {
    var icon = document.getElementById("site-favicon");
    if (!icon) return;
    var mood = icon.getAttribute("data-mood");
    if (mood === "default") return; // 用户资料等页面固定默认图标
    var base = icon.getAttribute("data-base");
    var timer = null;

    function setMood(name) {
      var next = base + name + ".png";
      if (icon.getAttribute("href") === next) return;
      icon.setAttribute("href", next);
    }
    function schedule() {
      if (timer) { clearTimeout(timer); timer = null; }
      setMood("happy");
      timer = setTimeout(function () { setMood("puzzled"); }, 60000);
      setTimeout(function () { /* 保留链式：puzzled 3 分钟后 sad */ }, 0);
      if (timer) {
        var sadTimer = setTimeout(function () { setMood("sad"); }, 180000);
        timer = { clear: function () { clearTimeout(sadTimer); } };
      }
    }
    function reset() { if (timer) clearTimeout(timer); setMood("happy"); setupTimers(); }
    function setupTimers() {
      window.setTimeout(function () { setMood("puzzled"); }, 60000);
      window.setTimeout(function () { setMood("sad"); }, 180000);
    }
    ["pointerdown", "keydown", "scroll", "touchstart"].forEach(function (evt) {
      window.addEventListener(evt, function () {
        clearTimeout(window.__favPuzzled);
        clearTimeout(window.__favSad);
        setMood("happy");
        window.__favPuzzled = setTimeout(function () { setMood("puzzled"); }, 60000);
        window.__favSad = setTimeout(function () { setMood("sad"); }, 180000);
      }, { passive: true });
    });
    setMood(mood);
    window.__favPuzzled = setTimeout(function () { setMood("puzzled"); }, 60000);
    window.__favSad = setTimeout(function () { setMood("sad"); }, 180000);
  })();

  /* ---------- 主题点赞 ---------- */
  var topicLike = document.querySelector("[data-topic-like]");
  if (topicLike) {
    topicLike.addEventListener("click", function () {
      var tid = topicLike.getAttribute("data-topic-like");
      fetch("/api/topic/" + tid + "/like", {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRFToken": CSRF }
      }).then(function (r) {
        if (!r.ok) throw new Error("操作失败");
        return r.json();
      }).then(function (data) {
        topicLike.classList.toggle("liked", data.liked);
        var count = topicLike.querySelector(".topic-like-count");
        if (count) count.textContent = data.count;
      }).catch(function (err) { window.alert(err.message || "操作失败"); });
    });
  }
