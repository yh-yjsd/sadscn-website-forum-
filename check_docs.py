"""检查 docs/ 静态站的内部链接、HTML 结构与基本规范。"""

import os
import re
import sys
from html.parser import HTMLParser

DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


class Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.errors = []
        self.links = []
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


def main():
    pages = sorted(f for f in os.listdir(DOCS) if f.endswith(".html"))
    problems = []
    total_links = 0
    for name in pages:
        path = os.path.join(DOCS, name)
        text = open(path, encoding="utf-8").read()
        checker = Checker()
        checker.feed(text)
        checker.close()
        if checker.stack:
            problems.append("%s: 未闭合的标签 %s" % (name, checker.stack))
        for err in checker.errors:
            problems.append("%s: %s" % (name, err))
        if not checker.has_head:
            problems.append("%s: 缺少 <head>" % name)
        if not checker.has_title:
            problems.append("%s: 缺少 <title>" % name)
        if name not in ("404.html", "index.html") and not checker.has_article:
            problems.append("%s: 正文没有 <article>" % name)
        if checker.inline_style:
            problems.append("%s: 有 %d 处内联 <style>" % (name, checker.inline_style))
        if checker.inline_script:
            problems.append("%s: 有 %d 处内联 <script>" % (name, checker.inline_script))
        for href in checker.links:
            total_links += 1
            if re.match(r"^(https?:|mailto:|#|data:)", href):
                continue
            target = href.split("#")[0].split("?")[0]
            if not target:
                continue
            resolved = os.path.normpath(os.path.join(DOCS, target))
            if not os.path.exists(resolved):
                problems.append("%s: 内部链接指向不存在的文件 %s" % (name, href))
        if "assets/site.css" not in text:
            problems.append("%s: 没有引用 ./assets/site.css" % name)
        if "assets/site.js" not in text:
            problems.append("%s: 没有引用 ./assets/site.js" % name)

    print("页面数: %d，内部链接: %d" % (len(pages), total_links))
    print("页面: " + ", ".join(pages))
    if problems:
        print("\n发现 %d 个问题：" % len(problems))
        for item in problems:
            print("  - " + item)
        return 1
    print("全部通过：标签闭合、样式脚本引用、内部链接均正常")
    return 0


if __name__ == "__main__":
    sys.exit(main())
