"""检查 docs/ 静态站的内部链接、HTML 结构与基本规范（递归扫描所有子目录）。"""

import os
import re
import sys
from html.parser import HTMLParser

DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
EXTERNAL = re.compile(r"^(https?:|mailto:|#|data:|javascript:|tel:)")
REFRESH_URL = re.compile(r"url\s*=\s*['\"]?([^'\";]+)", re.I)


class Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.errors = []
        self.links = []
        self.refresh = []
        self.styles = 0
        self.inline_style = 0
        self.inline_script = 0
        self.has_head = False
        self.has_title = False
        self.has_main = False
        self.has_article = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("style",):
            self.inline_style += 1
        if tag == "script":
            if not attrs.get("src"):
                self.inline_script += 1
        if tag == "head":
            self.has_head = True
        if tag == "title":
            self.has_title = True
        if tag == "main":
            self.has_main = True
        if tag == "article":
            self.has_article = True
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "meta" and (attrs.get("http-equiv") or "").lower() == "refresh":
            m = REFRESH_URL.search(attrs.get("content") or "")
            if m:
                self.refresh.append(m.group(1).strip())
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag == "a" and attrs and attrs[0][0] == "href":
            self.links.append(attrs[0][1])

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack:
            self.errors.append("多余的结束标签 </%s>" % tag)
            return
        if self.stack[-1] != tag:
            self.errors.append("标签未正确嵌套：期望 </%s>，遇到 </%s>" % (self.stack[-1], tag))
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        self.stack.pop()


def iter_pages():
    """返回 docs/ 下所有 HTML 页面的 (相对路径, 绝对路径)，按路径排序。"""
    pages = []
    for root, dirs, files in os.walk(DOCS):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".html"):
                path = os.path.join(root, name)
                rel = os.path.relpath(path, DOCS).replace(os.sep, "/")
                pages.append((rel, path))
    return sorted(pages)


def resolve(page_path, target):
    """把页面里的相对链接解析成磁盘路径；以 / 开头视为 docs/ 根。"""
    target = target.split("#")[0].split("?")[0]
    if not target:
        return None
    if target.startswith("/"):
        return os.path.normpath(os.path.join(DOCS, target.lstrip("/")))
    return os.path.normpath(os.path.join(os.path.dirname(page_path), target))


def main():
    pages = iter_pages()
    problems = []
    total_links = 0
    total_redirects = 0
    for rel, path in pages:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        checker = Checker()
        checker.feed(text)
        checker.close()
        if checker.stack:
            problems.append("%s: 未闭合的标签 %s" % (rel, checker.stack))
        for err in checker.errors:
            problems.append("%s: %s" % (rel, err))
        if not checker.has_head:
            problems.append("%s: 缺少 <head>" % rel)
        if not checker.has_title:
            problems.append("%s: 缺少 <title>" % rel)
        name = os.path.basename(path)
        is_redirect = bool(checker.refresh)
        if is_redirect:
            total_redirects += 1
        # 首页与 404 允许用 section 而不是 article；跳转页不需要 <article>
        if name not in ("404.html", "index.html") and not is_redirect and not checker.has_article:
            problems.append("%s: 正文没有 <article>" % rel)
        if checker.inline_style:
            problems.append("%s: 有 %d 处内联 <style>" % (rel, checker.inline_style))
        if checker.inline_script:
            problems.append("%s: 有 %d 处内联 <script>" % (rel, checker.inline_script))
        for href in checker.links:
            total_links += 1
            if EXTERNAL.match(href):
                continue
            resolved = resolve(path, href)
            if resolved is None:
                continue
            if not os.path.exists(resolved):
                problems.append("%s: 内部链接指向不存在的文件 %s" % (rel, href))
        for target in checker.refresh:
            if EXTERNAL.match(target):
                continue
            resolved = resolve(path, target)
            if resolved is None or not os.path.exists(resolved):
                problems.append("%s: 跳转目标指向不存在的文件 %s" % (rel, target))
        if "assets/site.css" not in text:
            problems.append("%s: 没有引用 ./assets/site.css" % rel)
        if "assets/site.js" not in text:
            problems.append("%s: 没有引用 ./assets/site.js" % rel)

    print("页面数: %d，内部链接: %d，跳转页: %d" % (len(pages), total_links, total_redirects))
    print("页面: " + ", ".join(rel for rel, _ in pages))
    if problems:
        print("\n发现 %d 个问题：" % len(problems))
        for item in problems:
            print("  - " + item)
        return 1
    print("全部通过：标签闭合、样式脚本引用、内部链接与跳转目标均正常")
    return 0


if __name__ == "__main__":
    sys.exit(main())
