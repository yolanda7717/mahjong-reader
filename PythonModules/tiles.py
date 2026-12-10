# -*- coding: utf-8 -*-
"""
识别系统 · 基础牌工具
=====================
从 engine.py 抽取的"纯牌编码/解析"工具，不含任何决策策略（向听/进张/推荐/算番）。
识别链路（snap_phone / table_flow / app.py 展示）只依赖这里，不依赖 engine。

牌编码: 0-26
  0-8   = 万 1-9
  9-17  = 筒 1-9
  18-26 = 条 1-9
（四川麻将无字牌、无花牌，共 27 种，每种 4 张，合计 108 张）
"""

SUIT_NAMES = ["万", "筒", "条"]
SUIT_LETTER = ["m", "p", "s"]


def tile_str(t: int) -> str:
    """数字编号 -> '3万' 之类中文显示。"""
    if t is None:
        return ""
    t = int(t)
    if t < 0 or t >= 27:
        return "?"
    return f"{t % 9 + 1}{SUIT_NAMES[t // 9]}"


def tile_from_str(s: str) -> int:
    """'3万' -> 2 ; 也支持 '3m' 风格。"""
    s = (s or "").strip()
    if not s:
        raise ValueError("空牌串")
    for i, name in enumerate(SUIT_NAMES):
        if name in s:
            num = int(s.split(name)[0])
            return (num - 1) + i * 9
    letter = s[-1].lower()
    if letter in SUIT_LETTER:
        num = int(s[:-1])
        return (num - 1) + SUIT_LETTER.index(letter) * 9
    raise ValueError(f"无法解析牌: {s}")


def parse_hand(text: str):
    """解析如 '123万 456筒 789条 11条' 或 '123m456p789s11s' 的手牌为 counts[27]。"""
    import re
    counts = [0] * 27
    text = (text or "").replace(" ", "")
    for m in re.finditer(r"(\d+)([mps])", text):
        suit = SUIT_LETTER.index(m.group(2))
        for ch in m.group(1):
            counts[(int(ch) - 1) + suit * 9] += 1
    for m in re.finditer(r"(\d+)([万筒条])", text):
        suit = SUIT_NAMES.index(m.group(2))
        for ch in m.group(1):
            counts[(int(ch) - 1) + suit * 9] += 1
    return counts


def suit_of(t: int) -> int:
    return int(t) // 9


def tile_suit(t: int) -> int:
    return int(t) // 9


def tile_rank(t: int) -> int:
    return int(t) % 9


def counts_to_tiles(counts):
    """counts[27] -> 按牌号展开的 tile 编号列表（每张牌一个元素）。"""
    out = []
    for t in range(27):
        out.extend([t] * int(counts[t]))
    return out


def sort_tiles(tiles):
    """牌号升序排序（万→筒→条）。"""
    return sorted(tiles)


# ---- 牌文本解析（供标注保存/语音报牌把牌名转牌号） ----
import re as _re

# 麻将牌正则：支持 "3万" / "123万"（连号） / "3m" / "5p" 风格
TILE_RE = _re.compile(r"([0-9]+(?:\s*[0-9]+)*)\s*([万m筒p条s索])")

# 花色同音字兜底（iOS 听写常把牌名识别错：桶/统→筒，调→条，晚→万）
_SUIT_FIX = {
    "桶": "筒", "统": "筒", "同": "筒", "铜": "筒", "痛": "筒",
    "调": "条", "挑": "条", "跳": "条", "吊": "条", "索": "条",
    "晚": "万", "湾": "万", "碗": "万", "完": "万",
}
# 中文数字 -> 阿拉伯数字（听写常把"123"识别成"一二三"）
_CN_DIGITS = {"一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
              "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}


def _norm_tiles_text(text):
    """把听写误差归一化：中文数字→阿拉伯、花色同音字→标准字。"""
    for cn, ar in _CN_DIGITS.items():
        text = text.replace(cn, ar)
    for k, v in _SUIT_FIX.items():
        text = text.replace(k, v)
    return text


def find_tiles(text):
    """从文本里抠出所有牌，返回 [tile_index,...]。
    兼容 iOS 听写误差：中文数字(一二三)转阿拉伯、花色同音字(桶/统→筒)兜底。"""
    text = _norm_tiles_text(text or "")
    out = []
    for m in TILE_RE.finditer(text):
        digits = _re.findall(r"\d", m.group(1))
        suit = m.group(2)
        for d in digits:
            out.append(tile_from_str(f"{d}{suit}"))
    return out
