"""生成可打印的源码 DOCX：封面 + 文件索引 + 逐文件代码（带行号）。"""

import datetime
import os
import subprocess
import sys
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "dist"

# 收集顺序：入口 → 应用 → 模板 → 静态 → 脚本/部署 → 测试/工具 → 配置
PATTERNS = [
    "run.py",
    "bootstrap.py",
    "app/*.py",
    "app/templates/*.html",
    "app/static/main.js",
    "app/static/style.css",
    "scripts/*.sh",
    "deploy/*.js",
    "init_db.py",
    "announce.py",
    "rotate_keys.py",
    "verify.py",
    "check_docs.py",
    "requirements.txt",
    ".env.example",
    "README.md",
    "docs/使用指南.md",
]

SKIP_DIRS = {".git", ".deps", ".venv", ".tools", "dist", "__pycache__", "verify-out",
             "uploads", "node_modules", ".github"}

MONO = "Consolas"
BODY = "Microsoft YaHei"


def run_git(*args):
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
        ).stdout.strip()
    except OSError:
        return ""


def collect_files():
    files = []
    seen = set()
    for pattern in PATTERNS:
        for path in sorted(ROOT.glob(pattern)):
            if not path.is_file():
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico",
                                       ".db", ".sqlite", ".zip", ".pyc"}:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            files.append(path)
    return files


def set_cell_font(run, name, size, bold=False, color=None):
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    if color:
        run.font.color.rgb = color
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)


def add_page_number(paragraph):
    run = paragraph.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_end)
    set_cell_font(run, BODY, 8)


def style_document(doc):
    normal = doc.styles["Normal"]
    normal.font.name = BODY
    normal.font.size = Pt(9)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), BODY)

    for name, size in (("Heading 1", 20), ("Heading 2", 13), ("Heading 3", 11)):
        style = doc.styles[name]
        style.font.name = BODY
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0x1F, 0x29, 0x37)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), BODY)


def cover(doc, commit, date_text, file_count, line_count):
    for _ in range(6):
        doc.add_paragraph()
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run("豆浆论坛")
    set_cell_font(run, BODY, 34, bold=True)
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = sub.add_run("源码清单（可打印版）")
    set_cell_font(run, BODY, 18)

    doc.add_paragraph()
    meta = [
        ("版本", commit or "unknown"),
        ("生成日期", date_text),
        ("文件数", str(file_count)),
        ("代码行数", str(line_count)),
        ("许可", "代码 MIT；用户内容默认 CC BY-NC-SA 4.0；版本公告 CC BY 4.0"),
    ]
    for key, value in meta:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("%s：%s" % (key, value))
        set_cell_font(run, BODY, 10)

    doc.add_paragraph()
    note = doc.add_paragraph()
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = note.add_run("本文件由 tools/make_source_docx.py 自动生成，内容与仓库提交一致。")
    set_cell_font(run, BODY, 9, color=RGBColor(0x6B, 0x72, 0x80))
    doc.add_page_break()


def add_file(doc, path, rel, index):
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return 0
    lines = text.splitlines()

    heading = doc.add_heading(level=2)
    run = heading.add_run("%03d. %s" % (index, rel))
    set_cell_font(run, MONO, 13, bold=True)

    info = doc.add_paragraph()
    run = info.add_run("%d 行 · %.1f KB" % (len(lines), path.stat().st_size / 1024.0))
    set_cell_font(run, BODY, 8, color=RGBColor(0x6B, 0x72, 0x80))

    code = doc.add_paragraph()
    code.paragraph_format.space_after = Pt(0)
    code.paragraph_format.line_spacing = 1.0
    for number, line in enumerate(lines, 1):
        run = code.add_run("%5d  %s" % (number, line))
        set_cell_font(run, MONO, 7.5)
        if number != len(lines):
            run.add_break(WD_BREAK.LINE)

    doc.add_page_break()
    return len(lines)


def main():
    OUT_DIR.mkdir(exist_ok=True)
    files = collect_files()
    doc = Document()
    style_document(doc)
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(1.4)
    section.right_margin = Cm(1.4)
    section.top_margin = Cm(1.6)
    section.bottom_margin = Cm(1.6)

    header = section.header.paragraphs[0]
    header.text = ""
    run = header.add_run("豆浆论坛 · 源码清单")
    set_cell_font(run, BODY, 8, color=RGBColor(0x6B, 0x72, 0x80))
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_page_number(footer)

    commit = run_git("rev-parse", "--short", "HEAD")
    date_text = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    total = 0
    for path in files:
        try:
            total += len(path.read_text(encoding="utf-8").splitlines())
        except UnicodeDecodeError:
            pass

    cover(doc, commit, date_text, len(files), total)

    # 文件索引
    doc.add_heading("文件索引", level=1)
    for index, path in enumerate(files, 1):
        rel = path.relative_to(ROOT).as_posix()
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(1)
        run = p.add_run("%03d  %s" % (index, rel))
        set_cell_font(run, MONO, 8.5)
    doc.add_page_break()

    done = 0
    for index, path in enumerate(files, 1):
        rel = path.relative_to(ROOT).as_posix()
        done += add_file(doc, path, rel, index)

    out = OUT_DIR / ("豆浆论坛-源码-%s.docx" % datetime.datetime.now().strftime("%Y%m%d"))
    doc.save(str(out))
    print("生成：%s" % out)
    print("文件 %d 个，代码 %d 行，提交 %s" % (len(files), done, commit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
