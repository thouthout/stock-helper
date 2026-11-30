"""把前端的纯逻辑（static/risk.js 风险提示、static/refresh.js 刷新节奏）也放进 pytest：用 Node 内置的测试运行器跑 tests/*.test.js。没装 Node 就跳过。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="没装 Node，跳过前端风险提示的测试")
def test_frontend_js_unit_tests_pass():
    files = sorted(str(p) for p in (ROOT / "tests").glob("*.test.js"))      # Node 22 不能直接传目录，要列出文件
    assert len(files) >= 2, files
    r = subprocess.run(["node", "--test", *files], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    passed = int(re.search(r"# pass (\d+)", r.stdout).group(1))
    assert passed >= 28 and "# fail 0" in r.stdout          # risk.test.js 18 个 + refresh.test.js 10 个
