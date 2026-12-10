# -*- coding: utf-8 -*-
"""向下压原则读牌（老师第25课后半 + 第26课），回应用户"实时关注牌局动向"。

老师原话（字幕 L20_26_SUBS.md 67.5–73.0 / 索引第946行）：
  "以小挂牌为例，简单来说就是 2压1、3压21、4压32；而5是中心牌，不具备向下压的特性；
   大挂牌同理：8压9、7压89、6压789。"

牌例（字幕 82.5–89.5）：
  - 定缺后三家要万，上家打出 3万 → 其 123万 或 234万 已组搭完，或根本没有 12/24万 搭子
  - 上家打出 7万 → 其 89万 边章搭子已组搭完，或根本没有 89万 边章搭子

核心语义：敌家打出一张序数牌 r，说明"r 的向下压一搭"（r 靠章方向的搭子）已经处理完
——要么已组进顺子，要么根本没有。两种情况下，被压住的邻牌 p 对敌家都已"定型"：
他不再把 p 当作待进张。据此得出两条可落地结论：

  1) 防守：被压住的 p 是相对安全牌——敌家对 p 的搭子已定型，打 p 不喂他；
  2) 读牌：敌家这一门的结构已定型，可作为其手牌结构/牌墙余张的推断证据。

信息边界：只用明牌（牌河/副露/定缺/自己手牌），不读暗牌、不采样。
牌编码 0-8万 9-17筒 18-26条，与主目录 tiles.py 一致。
"""
import os
import sys

SUITS = ("万", "筒", "条")
_BASE = {"万": 0, "筒": 9, "条": 18}

# 向下压映射（序数 1-9 为键，值为被压住的序数）。字幕精确原文：
#   2压1、3压21、4压32；5中心牌不压；8压9、7压89、6压789。
# 端点 1（无更小）与 9（无更大）不在映射内，不具备向下压对象。
PRESS = {
    2: (1,),         # 2 压 1
    3: (2, 1),       # 3 压 21
    4: (3, 2),       # 4 压 32
    # 5：中心牌，不具备向下压特性
    6: (7, 8, 9),    # 6 压 789
    7: (8, 9),       # 7 压 89
    8: (9,),         # 8 压 9
}

# 打出 r，向下压揭示"已组搭完"的可能顺子（人话结构描述）。
STRUCT = {
    2: ("123",),
    3: ("123", "234"),
    4: ("234", "345"),
    6: ("678", "789"),
    7: ("789",),
    8: ("789",),
}


def ti(name):
    s = str(name).strip()
    if len(s) < 2 or s[0] not in "123456789" or s[1] not in _BASE:
        raise ValueError("非法牌名: %r" % (name,))
    return _BASE[s[1]] + int(s[0]) - 1


def tn(i):
    return "%d%s" % (i % 9 + 1, SUITS[i // 9])


def _parse_tile(tile):
    if isinstance(tile, int):
        return tile
    return ti(tile)


def _seat_que(rec, seat):
    qb = rec.get("que_by_seat") or {}
    q = qb.get(seat) if isinstance(qb, dict) else None
    return SUITS.index(str(q)[0]) if q and str(q)[0] in SUITS else None


def _river(rec, seat):
    out = []
    for x in ((rec.get("river") or {}).get(seat) or []):
        s = str(x).strip()
        if s and s[0:1] in "123456789" and len(s) >= 2 and s[1] in "万筒条":
            try:
                out.append(ti(s))
            except Exception:
                pass
    return out


def press_read(rec, seat, tile):
    """读敌家 seat 打出的一张牌 tile 的向下压推断。

    返回 dict:
      ok, tile, idx, seat,
      pressed      被压住的牌索引列表（对敌家已定型、打它相对安全）
      pressed_cn   被压住的牌名
      zone         小挂/大挂/中心/端点
      structure    揭示的顺子描述（如 "123/234"）
      note         人话解释
    """
    idx = _parse_tile(tile)
    if not (0 <= idx < 27):
        return {"ok": False, "reason": "牌索引越界"}
    r = idx % 9 + 1
    base = idx - (r - 1)

    # 缺门牌 = 打缺，不做向下压读牌（与五种形式读牌同一口径）
    que = _seat_que(rec, seat)
    if que is not None and idx // 9 == que:
        return {"ok": True, "skip": True, "tile": tn(idx), "idx": idx, "seat": seat,
                "note": "缺门牌，打缺不读向下压"}

    if r == 5:
        return {"ok": True, "center": True, "tile": tn(idx), "idx": idx, "seat": seat,
                "zone": "中心", "pressed": [], "pressed_cn": [], "structure": [],
                "note": "5是中心牌，不具备向下压特性（不压任何牌）"}
    pressed_r = PRESS.get(r)
    if pressed_r is None:
        # 端点 1 / 9：无向下压对象
        return {"ok": True, "endpoint": True, "tile": tn(idx), "idx": idx, "seat": seat,
                "zone": "端点", "pressed": [], "pressed_cn": [], "structure": [],
                "note": "%s是端点牌，无向下压对象" % tn(idx)}

    pressed = [base + pr - 1 for pr in pressed_r]
    struct = STRUCT.get(r, ())
    zone = "小挂" if r <= 4 else "大挂"
    note = ("%s打出%s（%s）→ 其%s已组搭完，或根本没有该搭子；"
            "被压的%s对敌家已定型、打它不喂牌"
            % (seat, tn(idx), zone, "、".join(struct), "、".join(tn(p) for p in pressed)))
    return {"ok": True, "tile": tn(idx), "idx": idx, "seat": seat, "zone": zone,
            "pressed": pressed, "pressed_cn": [tn(p) for p in pressed],
            "structure": list(struct), "note": note}


def press_locked(rec):
    """扫三家对手全部非缺门弃牌，聚合向下压锁定信号。

    返回 dict:
      locked[27]  t 被几家对手通过向下压"压住"（t 是某敌家打出牌的邻牌，已定型）。
                  每张被压牌对同一家只计一次（避免一家打 3/4 万把 2 万压爆），
                  跨家累加，取值 0~3：几家对这张牌定型。
      seats       {seat: [press_read 明细]}
    """
    locked = [0] * 27
    seats = {}
    for seat in ("left", "top", "right"):
        pressed_set = set()
        reads = []
        for t in _river(rec, seat):
            r = press_read(rec, seat, t)
            if r.get("pressed"):
                reads.append(r)
                pressed_set.update(r["pressed"])
            elif r.get("ok") and not r.get("skip"):
                # 中心/端点也记一笔（无 pressed，但留 note 供诊断）
                reads.append(r)
        for p in pressed_set:
            locked[p] += 1
        seats[seat] = reads
    return {"locked": locked, "seats": seats}


if __name__ == "__main__":
    rec = {
        "hand": ["5万", "5万", "8万", "2筒", "3筒", "4筒", "7万", "8万"],
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "que_by_seat": {"left": "筒", "top": "条", "right": "筒"},
        "que": "条",
        "river": {
            # 上家(缺筒)打 3万、7万 → 压住 1/2万 与 8/9万
            "left": ["1筒", "2筒", "3万", "7万", "5万", "6万"],
            "top": ["1条", "2条", "3条", "4万"],
            "right": ["1筒", "2筒", "3筒", "6万"],
            "center": [],
        },
        "remaining": "40",
    }
    print("=== 单张向下压读牌 ===")
    for t in ("3万", "7万", "5万", "1万", "9万", "6万"):
        print(" ", t, "→", press_read(rec, "left", t)["note"])
    print("\n=== 三家聚合锁定 ===")
    pl = press_locked(rec)
    locked_cn = {tn(i): pl["locked"][i] for i in range(27) if pl["locked"][i]}
    print(" 被压住的牌(几家定型):", locked_cn)
    for seat in ("left", "top", "right"):
        print("  %s:" % seat, [r["tile"] for r in pl["seats"][seat]])
