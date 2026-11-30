"""技能（skill）：一份 SKILL.md 就是一套「看什么、怎么看」的方法，助手在需要时读它的正文，按里面的规则回答。只用标准库。

格式是通用的 Agent Skills 写法：一个文件夹一份 SKILL.md，开头两行 --- 之间是说明，后面是正文。

    skills/
      left-right-positioning/
        SKILL.md

开头认这几项（别的忽略）：
    name          必填，和文件夹同名，小写字母、数字、减号
    description   必填，一两句话：这个技能做什么、什么时候用。助手靠它决定要不要读正文
    title         选填，给人看的中文名；不写就用 name
    limits        选填，在这个助手里用它有什么限制（比如哪些数据取不到），会原样给用户看

这里只读文字。技能文件夹里的脚本一律不执行：需要计算的，由助手自带的工具来做（比如仓位倒推用 position_size）。
目录默认是项目根下的 skills/，可以用环境变量 T0_SKILLS_DIR 换。技能内容是使用者自己的方法，不随代码仓库分发。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_BODY = 40_000                 # 正文太长会把模型的上下文占满，超出的截掉
MAX_SKILLS = 50

_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def root() -> Path:
    return Path(os.environ.get("T0_SKILLS_DIR") or Path(__file__).resolve().parent.parent / "skills")


def parse(text: str) -> tuple[dict[str, str], str]:
    """拆出开头的说明和正文。说明只认最外层的「键: 值」，不解析嵌套（嵌套的那几行直接跳过）。"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta: dict[str, str] = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)          # 行首不能有空格：嵌套的键不要
        if m and m.group(2).strip():
            meta[m.group(1)] = m.group(2).strip().strip("\"'")
    return meta, text[end + 4:].lstrip("\n")


def _load(d: Path) -> dict[str, Any] | None:
    f = d / "SKILL.md"
    try:
        if not NAME_RE.match(d.name) or not f.is_file():
            return None
        mtime = f.stat().st_mtime
        hit = _cache.get(str(f))
        if hit and hit[0] == mtime:
            return hit[1]
        meta, body = parse(f.read_text(encoding="utf-8"))
    except OSError:
        return None
    if meta.get("name") != d.name or not meta.get("description") or not body.strip():
        return None
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n\n（正文太长，后面的没有读入）"
    s = {"name": d.name, "title": meta.get("title") or d.name, "description": meta["description"][:600], "limits": (meta.get("limits") or "")[:400], "body": body}
    _cache[str(f)] = (mtime, s)
    return s


def all_skills() -> list[dict[str, Any]]:
    try:
        dirs = sorted(p for p in root().iterdir() if p.is_dir())
    except OSError:
        return []
    return [s for s in (_load(d) for d in dirs[:MAX_SKILLS * 2]) if s][:MAX_SKILLS]


def get(name: str) -> dict[str, Any] | None:
    if not isinstance(name, str) or not NAME_RE.match(name):          # 名字只能是这种形状，所以拼不出别的路径
        return None
    return _load(root() / name)


def catalog() -> list[dict[str, str]]:
    """给页面和提示词用的目录：不含正文。"""
    return [{"name": s["name"], "title": s["title"], "description": s["description"], "limits": s["limits"]} for s in all_skills()]
