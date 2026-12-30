"""Compare exit-code-only acceptance with snapshot-bound verification."""


def can_submit(candidate, snapshot, exit_code, executed, failed, errors, required):
    return (
        bool(candidate) and candidate == snapshot and exit_code == 0
        and executed > 0 and failed == errors == 0 and required
    )


if __name__ == "__main__":
    cases = [
        # label, snapshot, exit code, executed, failed, errors, required passed, expected
        ("正常通过", "v2", 0, 3, 0, 0, True, True),
        ("没有测试", "v2", 0, 0, 0, 0, False, False),
        ("旧版报告", "v1", 0, 3, 0, 0, True, False),
        ("无关测试", "v2", 0, 3, 0, 0, False, False),
        ("包装脚本吞错", "v2", 0, 3, 0, 1, True, False),
        ("进程异常", "v2", 1, 3, 0, 0, True, False),
    ]
    for label, *report, expected in cases:
        accepted = can_submit("v2", *report)
        print(label, "仅退出码", report[1] == 0, "门禁", accepted)
        assert accepted == expected, label
