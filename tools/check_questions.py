"""Validate the 12 topic pages and the links to canonical answers."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BANK = ROOT / "04-interview" / "questions"
COUNTS = (24, 20, 20, 20, 30, 20, 20, 20, 15, 20, 15, 20)


def check():
    titles, targets = set(), set()
    for topic, count in enumerate(COUNTS, 1):
        page = BANK / f"{topic:02}.md"
        text = page.read_text(encoding="utf-8")
        questions = re.split(r"^### (\d{3})　(.+)$", text, flags=re.M)[1:]
        if len(questions) != count * 3:
            raise ValueError(f"{page}: expected {count} questions")
        for number, title, body in zip(*[iter(questions)] * 3):
            key = re.sub(r"[\W_]", "", title.casefold())
            if int(number) != len(titles) + 1 or key in titles:
                raise ValueError(f"{page}: duplicate or out of order {number} {title}")
            titles.add(key)
            link = re.search(r"\[阅读原文解答\]\(([^#]+)#([\w-]+)\)", body)
            if link:
                source = (BANK / link[1]).resolve()
                target = source, link[2]
                marker = f'<a id="{link[2]}"></a>'
                if target in targets or source.read_text(encoding="utf-8").count(marker) != 1:
                    raise ValueError(f"{number}: duplicate or missing {target}")
                targets.add(target)
            elif not re.search(r"</summary>\s*[^<\s][^<]+</details>", body):
                raise ValueError(f"{number}: missing answer")
    print(f"{len(titles)} 题，{len(targets)} 个原文锚点，{len(titles)-len(targets)} 个折叠答案")


if __name__ == "__main__":
    check()
