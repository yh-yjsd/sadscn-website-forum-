(function () {
  var root = document.documentElement;

  // 主题：优先跟随上次选择，其次跟随系统
  try {
    var saved = localStorage.getItem("docs-theme");
    if (saved === "dark" || saved === "light") root.dataset.theme = saved;
  } catch (e) {}

  var btn = document.getElementById("theme-toggle");
  if (btn) {
    btn.addEventListener("click", function () {
      var current =
        root.dataset.theme ||
        (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      var next = current === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      try {
        localStorage.setItem("docs-theme", next);
      } catch (e) {}
    });
  }

  // 当前页高亮
  var page = location.pathname.split("/").pop() || "index.html";
  var links = document.querySelectorAll(".nav a");
  for (var i = 0; i < links.length; i++) {
    if (links[i].getAttribute("href") === "./" + page) {
      links[i].setAttribute("aria-current", "page");
    }
  }
})();
