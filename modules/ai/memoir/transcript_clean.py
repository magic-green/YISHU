# -*- coding: utf-8 -*-
"""转写稿脏数据清理：车载智能驾驶提示音。

owner 经常边开车边录音，所以车的 ADAS 语音提示会被 ASR 当成他说的话转写进来，
有时整句独立成句，有时直接劈进一句话中间。这些不是回忆内容，一律丢弃。

实测这条链路在 7 篇转写稿里全部出现，共清掉一百多字。
"""
import re

# 长片段在前，短片段在后。全部是车机提示音，不是他讲的内容。
FRAGS = [
    "您正在控制方向，请注意接管。",
    "您正在控制方向，请注意接管",
    "您正在控制方向。",
    "您正在控制方向，",
    "您正在控制方向",
    "您正在控制方",
    "请注意接管。",
    "请注意接管",
    "请接管。",
    "接管。",
    "已退至acc请控制方向。",
    "已退至acc请控制方向",
    "已退至C请制方向。",
    "已退至C请制方向",
    "已退至acc",
    "已退出",
    "请控制方向。",
    "请控制方向",
    "请制方向",
    "正在控制方向，",
    "正在控制方向。",
    "正在控制方",
    "控制方向。",
    "控制方向",
    "已退至",
    "退C",
    "Sous?",
]

# 兜底：上面删完还剩零碎的车机词，整段再扫一遍
_RESIDUE = re.compile(r"(?:正在)?控制方?向[。，,]?|请注意?接管[。]?|已退至\s*(?:acc|ACC|C)?|Sous\?")


def clean_sentence(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        for f in FRAGS:
            s = s.replace(f, "")
    s = _RESIDUE.sub("", s)
    return s.strip()


def clean_text(t: str) -> str:
    prev = None
    while prev != t:
        prev = t
        for f in FRAGS:
            t = t.replace(f, "")
    return _RESIDUE.sub("", t)


if __name__ == "__main__":
    import io, os, sqlite3
    from pathlib import Path
    db = sqlite3.connect(str(Path(__file__).resolve().parents[3] / "data" / "yishu.db"))
    db.row_factory = sqlite3.Row
    tot = 0
    for r in db.execute("select id,transcript_path from memoir_recordings where transcript_chars>100"):
        t = io.open(r["transcript_path"], encoding="utf-8").read().split("## 原文转录", 1)[-1]
        c = clean_text(t)
        d = len(t) - len(c)
        tot += d
        left = len(_RESIDUE.findall(c))
        print(f"{r['id'][:8]}  -{d:3d} 字   残留 {left}")
    print("共清掉", tot, "字")
