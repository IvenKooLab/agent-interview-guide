#!/usr/bin/env python3
"""仓库体检：相对链接可达性、占位符残留、新骨架抽查。

用法：python3 tools/check_wiki.py [仓库根目录]
根目录默认取本脚本所在目录的上一级，因此工作区迁移后无需改动。
"""
import os
import re
import sys

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACEHOLDERS = ["TODO", "待补", "Lorem", "???"]
problems = []

md_files = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d != ".git"]
    for fn in filenames:
        if fn.endswith(".md"):
            md_files.append(os.path.join(dirpath, fn))

# 新骨架抽查（仅正文，不含索引）
fc = os.path.join(ROOT, "05-function-calling")
for fn in sorted(os.listdir(fc)):
    if not fn.endswith(".md") or fn == "README.md" or fn.startswith(("13-", "14-")):
        continue
    text = open(os.path.join(fc, fn), encoding="utf-8").read()
    for sec in ["## 1. 一个真实场景", "## 2. 机制", "## 8."]:
        if sec not in text:
            problems.append(f"{fn}: 缺少 {sec}")
    for ph in PLACEHOLDERS:
        if re.search(rf"\b{re.escape(ph)}\b", text):
            problems.append(f"{fn}: 疑似占位符 {ph}")

# 相对链接（剥掉代码块再扫，避免把函数签名当链接）
link_re = re.compile(r"\[([^\]]*)\]\((?!https?://|#|mailto:)([^)]+)\)")
checked = 0
for path in md_files:
    base = os.path.dirname(path)
    text = re.sub(r"```.*?```", "", open(path, encoding="utf-8").read(), flags=re.S)
    for label, target in link_re.findall(text):
        target = target.split("#")[0].strip()
        if not target:
            continue
        checked += 1
        if not os.path.exists(os.path.normpath(os.path.join(base, target))):
            problems.append(f"{os.path.relpath(path, ROOT)}: 死链 [{label}]({target})")

print(f"检查了 {len(md_files)} 个文件、{checked} 条相对链接")
if problems:
    print(f"发现 {len(problems)} 个问题：")
    for p in problems:
        print("  -", p)
    sys.exit(1)
print("✅ 全部通过")
