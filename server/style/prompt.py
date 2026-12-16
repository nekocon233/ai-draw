"""风格迁移的提示词，以及「看图写说明」。

参考图的顺序固定：第 1 张是要转的目标，之后每对样例依次是旧图、新图。
模板来自基线 1 的 P1（类比加描述）；参考组没写说明时只做类比（相当于 P2）。
改动模板时把 VERSION 加一，候选里记着用的是哪一版。
"""
from __future__ import annotations

import base64
import re
from typing import Optional

from utils.image_mentions import IMAGE_MENTION

VERSION = 1
MAX_PAIRS = 3
MAX_NOTES = 300

KEEP = (
    "<image1> 的形状、轮廓位置、大小和画面内容全部不变，不添加、删除或移动任何东西；"
    "碎图被切断的边保持切断，不补画也不描边；白色空白保持纯白。"
)

DESCRIBE_SYSTEM = (
    "你是游戏美术的画风顾问。用户给你同一张画的两个版本：第一张是旧画风，第二张是新画风。"
    "只说画风怎么变了：描线的颜色、粗细和质感，填色的质感（颗粒、纸纹、笔触），配色的整体变化。"
    "不要描述画面内容、人物或动作，不要提哪里多了或少了东西。"
    "用一两句中文写成给画师的改法说明，不超过 80 个字，不要分点，不要加引号。"
)
DESCRIBE_PROMPT = "第一张是旧画风，第二张是同一张画的新画风。写出从旧画风改成新画风的做法。"


def clean_notes(text: Optional[str]) -> str:
    """说明里不能带图片引用（会和参考图编号冲突），空白合并，截到 300 字。"""
    text = IMAGE_MENTION.sub("", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_NOTES]


def build(pairs: int, notes: str = "") -> str:
    """pairs 是这次带了几对样例（1–3）。"""
    if not 1 <= pairs <= MAX_PAIRS:
        raise ValueError("样例数量不对")
    notes = clean_notes(notes).rstrip("。；;，, ")
    tags = [f"<image{2 * index + 2}> → <image{2 * index + 3}>" for index in range(pairs)]
    if pairs == 1:
        intro = "<image2> 和 <image3> 是同一张画的旧画风和新画风。"
    else:
        intro = f"{'、'.join(tags)} 是同一种画风变化的 {pairs} 组例子：每组前一张是旧画风，后一张是同一张画的新画风。"
    change = f"把 <image1> 按同样的变化改成新画风：{notes}。" if notes else "把 <image1> 按同样的变化改成新画风。"
    return intro + change + KEEP


def data_url(png: bytes) -> str:
    return f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"


def describe(old_png: bytes, new_png: bytes, model=None) -> str:
    """让 Codex 视觉模型看一对样例，写出画风变化的说明。会抛 LLMServiceUnavailable。"""
    from utils.llm import LanguageModel

    model = model or LanguageModel()
    text = model.complete(DESCRIBE_PROMPT, system=DESCRIBE_SYSTEM, images=[data_url(old_png), data_url(new_png)])
    text = text.strip().strip("“”\"'「」")
    return clean_notes(text)[:120]
