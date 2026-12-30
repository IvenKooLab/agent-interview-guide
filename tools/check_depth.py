#!/usr/bin/env python3
"""深度版验收：篇幅、八段结构、中性例子、段落密度、禁用词。

用法：python3 tools/check_depth.py [仓库根目录]
根目录默认取本脚本所在目录的上一级，因此工作区迁移后无需改动。
"""
import glob
import os
import re
import sys

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
problems = []

REQUIRED = ["## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## 7.", "## 8."]
MUST_WORDS = ["边界", "面试怎么答", "延伸阅读"]
BANNED = ["赋能", "闭环", "抓手", "打通", "沉淀"]


def para_ratio(text):
    """每个 H2 小节里散文行占比；纯参考/列表型小节与表格型小节不计入。"""
    blocks = re.split(r"\n## ", text)
    worst = (1.0, "")
    for b in blocks[1:]:
        title = b.split("\n", 1)[0][:30]
        if any(k in title for k in ("延伸阅读", "参考", "目录", "速查", "面试怎么答", "答法")):
            continue
        body = [l for l in b.split("\n")[1:] if l.strip()]
        if len(body) < 6:
            continue
        table_rows = [l for l in body if l.lstrip().startswith("|")]
        if len(table_rows) >= 3:          # 对比/边界/答法用表格是设计意图
            continue

        def is_prose(l):
            st = l.lstrip()
            if st.startswith("**"):        # 加粗引题段落算散文
                return True
            if st.startswith(("-", "*", "|", "#", ">", "```")):
                return False
            return not re.match(r"^\d+\.", st)

        prose = [l for l in body if is_prose(l)]
        r = len(prose) / len(body)
        if r < worst[0]:
            worst = (r, title)
    return worst


print(f"{'文件':44s} {'字符':>7s} {'行':>5s} {'H2':>3s} {'最贫瘠小节':>8s}")
targets = []
for d in ["00-llm-basics", "01-rag", "02-langchain", "03-agent-loop", "05-function-calling"]:
    for f in sorted(glob.glob(os.path.join(ROOT, d, "*.md"))):
        name = os.path.basename(f)
        if name.startswith(("13-", "14-")) or name == "README.md":
            continue
        targets.append(f)

for f in targets:
    name = os.path.basename(f)
    t = open(f, encoding="utf-8").read()
    n = len(t)
    lines = t.count("\n") + 1
    h2 = len(re.findall(r"^## ", t, re.M))
    r, title = para_ratio(t)
    print(f"{os.path.relpath(f, ROOT):44s} {n:7d} {lines:5d} {h2:3d} {r:6.2f} {title}")
    if n < 12000:
        problems.append(f"{name}: 仅 {n} 字符（要求 ≥12000）")
    for sec in REQUIRED:
        if sec not in t:
            problems.append(f"{name}: 缺少章节 {sec}")
    for w in MUST_WORDS:
        if w not in t:
            problems.append(f"{name}: 缺少 '{w}' 相关内容")
    for b in BANNED:
        if b in t:
            problems.append(f"{name}: 出现禁用内容 '{b}'")
    if r < 0.45:
        problems.append(f"{name}: 小节 '{title}' 几乎只有列表（prose {r:.2f}）")

print()
if problems:
    print(f"发现 {len(problems)} 个问题：")
    for p in problems:
        print("  -", p)
    sys.exit(1)
print("✅ 深度版验收通过")
