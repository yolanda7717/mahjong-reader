# -*- coding: utf-8 -*-
"""读牌地基：读"对手打出的一张牌"属于五种形式的哪一种（老师 L9 算牌核心原理）。

老师原话（L27_44 字幕 3708–3838 段）：
  "分析敌家打出来的牌，在他手上有没有靠章……一张牌被打出时存在的五种形式：
    1. 孤章         —— 没有靠章的牌，价值最低，最容易被打出
    2. 顺子多章     —— 顺子里多出来的一张（1223 / 2234 / 2345 三种）
    3. 对子多章     —— 对子多一张（223），想进/已叫 14
    4. 对子靠章     —— 搭子靠章（233），打 2 靠 33，很大概率已下叫、3 做将
    5. 打防守       —— 一对几乎无价值时被打出

  三条推论（排除法）：
    (a) 打出的牌大概率不是一坎（成坎成对更可能留）
    (b) 生章可排除四连（2345 进章多，会留）
    (c) 跟打可排除对子多章（2234 有对子会碰，不会跟打）

  逆推法牌例：两家要万、我握 888万、别家打 7万 → 排除孤章与独立对子，
  只剩顺子多章(6778)/对子多章(778)/对子靠章 → 若是，8 万的杠就杠不到。

这是确定性读牌（只用明牌：牌河/副露/定缺/自己手牌），不采样、不读暗牌。
它比 goal_infer（做大盘子）和 opp_mind（换位采样）更底层——是"看他打出什么，
就判定那张牌在他手里是什么结构"的地基。
"""
import os
import sys

SUITS = ("万", "筒", "条")
_BASE = {"万": 0, "筒": 9, "条": 18}
FORMS = ("孤章", "顺子多章", "对子多章", "对子靠章", "打防守")


def ti(name):
    s = str(name).strip()
    if len(s) < 2 or s[0] not in "123456789" or s[1] not in _BASE:
        raise ValueError("非法牌名: %r" % (name,))
    return _BASE[s[1]] + int(s[0]) - 1


def tn(i):
    return "%d%s" % (i % 9 + 1, SUITS[i // 9])


def _parse_tile(tile):
    """接受索引 int 或牌名 str，统一返回索引。"""
    if isinstance(tile, int):
        return tile
    return ti(tile)


def _visible_counts(rec):
    """明牌可见张数：我手牌 + 四家副露(杠按4) + 四家牌河。"""
    seen = [0] * 27

    def add(tiles, n=1):
        for t in tiles:
            if 0 <= t < 27:
                seen[t] += n

    add([ti(x) for x in (rec.get("hand") or [])
         if str(x).strip() and str(x).strip()[0:1] in "123456789"])
    for seat in ("self", "left", "top", "right"):
        for m in ((rec.get("melds") or {}).get(seat) or []):
            tile = m.get("tile") if isinstance(m, dict) else None
            kind = str(m.get("kind", "pong")).lower() if isinstance(m, dict) else "pong"
            if tile:
                add([ti(str(tile))], 4 if ("gang" in kind or "杠" in kind) else 3)
    for seat in ("left", "top", "right", "center"):
        add([ti(x) for x in ((rec.get("river") or {}).get(seat) or [])
             if str(x).strip() and str(x).strip()[0:1] in "123456789"])
    return seen


def _public_counts(rec):
    """别人牌池可见张数：四家牌河 + 四家副露（不含我手牌）。
    用于"断章"判断——老师说的"14条断章"是别人打光了，不是我自己握着。"""
    seen = [0] * 27

    def add(tiles, n=1):
        for t in tiles:
            if 0 <= t < 27:
                seen[t] += n

    for seat in ("self", "left", "top", "right"):
        for m in ((rec.get("melds") or {}).get(seat) or []):
            tile = m.get("tile") if isinstance(m, dict) else None
            kind = str(m.get("kind", "pong")).lower() if isinstance(m, dict) else "pong"
            if tile:
                add([ti(str(tile))], 4 if ("gang" in kind or "杠" in kind) else 3)
    for seat in ("left", "top", "right", "center"):
        add([ti(x) for x in ((rec.get("river") or {}).get(seat) or [])
             if str(x).strip() and str(x).strip()[0:1] in "123456789"])
    return seen


def _neighbor_seen(idx, seen):
    """X 的两个靠章（X±1，同门内）与两间章（X±2）的可见张数合计。"""
    s = idx // 9
    lo = s * 9
    n = 0
    for d in (-2, -1, 1, 2):
        j = idx + d
        if lo <= j < lo + 9:
            n += seen[j]
    return n


def _near_seen(idx, seen):
    """X±1（紧靠章）可见张数。"""
    s = idx // 9
    lo = s * 9
    n = 0
    for d in (-1, 1):
        j = idx + d
        if lo <= j < lo + 9:
            n += seen[j]
    return n


def _genbutsu(rec, idx, seat):
    """X 是否某家现物（已在别家牌河里出现过）。跟打=上/对家先打过。"""
    rivers = rec.get("river") or {}
    before = []
    for s in ("left", "top", "right"):
        if s == seat:
            continue
        before += [ti(x) for x in rivers.get(s, []) if str(x).strip() and str(x).strip()[0:1] in "123456789"]
    return idx in before


def _demand_n(rec, suit_idx):
    """有多少家"要"这一门（血战里每家缺一门，要某门 = 未缺该门）。"""
    qb = rec.get("que_by_seat") or {}
    if not isinstance(qb, dict) or not qb:
        return 3  # 未知时按常规 3 家
    want = 0
    for seat, q in qb.items():
        if seat == "self":
            continue
        qs = str(q)[0] if q else ""
        if qs in SUITS and SUITS.index(qs) != suit_idx:
            want += 1
    return max(1, want)


def _phase(rec):
    """阶段：早期/中后期。用剩余牌数估计（血战 108 张，序盘剩得多）。"""
    try:
        rem = int(rec.get("remaining") or "0")
    except Exception:
        rem = 0
    if rem > 60:
        return "early"
    if rem > 28:
        return "mid"
    return "late"


def read_discard(rec, seat, tile, seen=None):
    """读对手 seat 打出的一张牌 tile，判定五种形式的概率。

    返回 dict:
      ok, tile, idx, seat, phase,
      forms {形式: 概率0~1}, best, second,
      facts (命中的推论/证据), action_hint, structure
    """
    idx = _parse_tile(tile)
    if not (0 <= idx < 27):
        return {"ok": False, "reason": "牌索引越界"}
    # 老师 L9："只要不是他定缺的那一门牌，打出来的任何一张牌都可以分析"
    # ——缺门牌是打缺，不做五种形式读牌。
    qb = rec.get("que_by_seat") or {}
    q = qb.get(seat) if isinstance(qb, dict) else None
    if q and str(q)[0] in SUITS and SUITS.index(str(q)[0]) == idx // 9:
        return {"ok": True, "skip": True, "tile": tn(idx), "idx": idx, "seat": seat,
                "note": "缺门牌，打缺不读五种形式"}
    if seen is None:
        seen = _visible_counts(rec)
    # 生章=牌池里没现过：要排除他自己刚打出的这张（老师"牌池中没现过"指别人+我，不含他自己）
    own_river = [ti(x) for x in ((rec.get("river") or {}).get(seat) or [])
                 if str(x).strip() and str(x).strip()[0:1] in "123456789"]
    x_seen = seen[idx] - own_river.count(idx)
    seen_pub = _public_counts(rec)
    near_pub = _near_seen(idx, seen_pub)   # 别人牌池里 X±1 现张 → 断章证据
    neigh = _neighbor_seen(idx, seen)      # 含我手牌的靠章现张 → 孤章证据
    gen = _genbutsu(rec, idx, seat)
    phase = _phase(rec)
    want = _demand_n(rec, idx // 9)

    # ---- 五种形式的证据分（0~100，可解释） ----
    s_gu = 20      # 孤章基线
    s_shun = 22    # 顺子多章基线
    s_dui = 20     # 对子多章基线
    s_kao = 18     # 对子靠章基线
    s_def = 12     # 打防守基线

    facts = []

    # 生章/熟章：X 本身现张
    is_sheng = (x_seen == 0)
    if is_sheng:
        # (b) 生章可排除四连(2345)——四连进章多会留，生章打出来不是四连
        s_shun -= 10
        s_gu += 4
        facts.append("X是生章→排除四连2345，顺子多章降权")
    else:
        # 熟章更可能是孤章或顺子多章（1223/2234 里多出的那张）
        s_gu += 6
        s_shun += 8
        facts.append("X已现%d张(熟章)→孤章/顺子多章升权" % x_seen)

    # 靠章现张：靠章越多越像孤章（X 没靠章了）；紧靠章断章→对子靠章强证据
    if near_pub >= 3:
        # (对子靠章关键证据) X±1 被别人牌池打光(断章)
        s_kao += 22
        s_gu += 4
        facts.append("X±1被别人牌池打光%d张(断章)→对子靠章强证据(做将)" % near_pub)
    if neigh >= 6:
        # 靠章几乎全现 → 孤章/打防守
        s_gu += 10
        s_def += 8
        facts.append("X靠章现%d张→孤章/打防守升权" % neigh)
    elif neigh == 0 and not is_sheng:
        # 靠章一张没现 → X 很可能是搭子里的牌，不是孤章
        s_gu -= 8
        facts.append("X靠章全未现→排除孤章，是搭子/顺子里的一张")

    # 跟打：(c) 跟打可排除对子多章(2234)
    if gen:
        s_dui -= 16
        facts.append("跟打→排除对子多章(2234有对子会碰)")

    # 阶段
    if phase == "early":
        s_gu += 6
        facts.append("早期打出→孤章概率高")
    elif phase == "late":
        s_kao += 6
        s_def += 6
        facts.append("中后期打出→对子靠章/打防守升权")

    # 多家要这门（老师 L9：两家要的牌，没有靠章概率小，孤章也会留，独立对子更难拆）
    if want >= 2 and phase != "early":
        s_gu -= 10
        s_def -= 4
        facts.append("%d家要这门→排除孤章/独立对子(孤章也留、对子难拆)" % want)

    raw = {"孤章": s_gu, "顺子多章": s_shun, "对子多章": s_dui,
           "对子靠章": s_kao, "打防守": s_def}
    # 截断到 [0, 100] 后归一
    for k in raw:
        raw[k] = max(0, min(100, raw[k]))
    tot = sum(raw.values()) or 1
    forms = {k: round(v / tot, 3) for k, v in raw.items()}
    ranking = sorted(forms.items(), key=lambda x: -x[1])
    best, best_p = ranking[0]
    second, second_p = ranking[1]

    # ---- 结构推断 + 可执行建议 ----
    structure = _structure(best, idx, near_pub, phase)
    action_hint = _action_hint(best, idx, x_seen, near_pub, gen)

    return {
        "ok": True, "tile": tn(idx), "idx": idx, "seat": seat, "phase": phase,
        "x_seen": x_seen, "near_pub": near_pub, "neigh_all": neigh, "genbutsu": gen, "want_n": want,
        "forms": forms, "best": best, "best_p": best_p,
        "second": second, "second_p": second_p,
        "facts": facts, "structure": structure, "action_hint": action_hint,
    }


def _structure(best, idx, near, phase):
    name = tn(idx)
    if best == "孤章":
        return "%s在他手上大概率无靠章，是废张" % name
    if best == "顺子多章":
        return "%s是顺子里多出的一张（1223/2234/2345之一），打出不心疼" % name
    if best == "对子多章":
        return "%s是对子多一张（223型），他可能想进/已叫靠张" % name
    if best == "对子靠章":
        return "%s是搭子靠章（233型），他很可能已下叫、%s做将" % (name, tn(idx + 1) if idx % 9 < 8 else tn(idx - 1))
    return "%s是一对几乎无价值时打出（防守）" % name


def _action_hint(best, idx, x_seen, near, gen):
    name = tn(idx)
    if best in ("对子靠章", "对子多章"):
        return "他可能已下叫，%s附近是危险章，别轻易点" % name
    if best == "孤章" and x_seen == 0:
        return "%s是生章孤张，打出去风险低但可能被吃进" % name
    if best == "顺子多章":
        return "%s他打出不心疼，靠张可放心" % name
    return None


def gang_waitable(rec, seat, tile, seen=None):
    """逆推法：判断"我手握 XXX、别家打出 X"时，X 的下一张(杠材)是否还杠得到。

    老师牌例：两家要万、我握 888万、别家打 7万 → 排除孤章/独立对子，
    剩顺子多章(6778)/对子多章(778)/对子靠章 → 若是，8万杠不到；不是则可等。
    """
    idx = _parse_tile(tile)
    if idx % 9 == 8:  # 9 没有下一张
        return {"ok": False, "reason": "9无下张"}
    next_idx = idx + 1
    # 别家缺这门 → 他的这门牌全要打光（含 next_idx），我的杠材会出来，可等杠
    qb = rec.get("que_by_seat") or {}
    q = qb.get(seat) if isinstance(qb, dict) else None
    if q and str(q)[0] in SUITS and SUITS.index(str(q)[0]) == idx // 9:
        return {"ok": True, "waitable": True, "hold": 0,
                "note": "%s缺%s门→他这门牌全打光，%s可等杠" % (seat, SUITS[idx // 9], tn(next_idx))}
    if seen is None:
        seen = _visible_counts(rec)
    # 我要杠的是 next_idx，我手里握的牌数（rec.hand 里 next_idx 的张数）
    my_hold = sum(1 for x in (rec.get("hand") or [])
                  if str(x).strip() and str(x).strip()[0:1] in "123456789" and ti(x) == next_idx)
    if my_hold < 3:
        return {"ok": False, "reason": "我未握暗刻", "hold": my_hold}

    # 老师逆推法（L9 第二牌例）：两家要这门 → 排除孤章和独立对子，
    # 他打出的相邻牌必是"顺子多章(6778)/对子多章(778)/对子靠章(778)"，
    # 这些结构都把 next_idx 捏在手里 → 杠不到。
    want = _demand_n(rec, idx // 9)
    phase = _phase(rec)
    if want >= 2 and phase != "early":
        return {"ok": True, "waitable": False, "hold": my_hold, "want_n": want,
                "note": "%d家要这门→排除孤章/独立对子，他打%s必是多章，%s被他捏住、杠不到"
                        % (want, tn(idx), tn(next_idx))}
    # 冷门门（仅 1 家要）或早期：可能是孤章/独立对子，可等杠（仍给 read_discard 佐证）
    r = read_discard(rec, seat, tile, seen=seen)
    stuck = ("顺子多章", "对子多章", "对子靠章")
    if r["best"] in stuck:
        return {"ok": True, "waitable": False, "hold": my_hold, "want_n": want,
                "read": r["best"], "note": "他打%s像%s，%s大概率杠不到" % (r["tile"], r["best"], tn(next_idx))}
    return {"ok": True, "waitable": True, "hold": my_hold, "want_n": want,
            "read": r["best"], "note": "他打%s像%s，%s可等杠" % (r["tile"], r["best"], tn(next_idx))}


if __name__ == "__main__":
    rec = {
        "hand": ["8万", "8万", "8万", "2筒", "3筒", "4筒", "5条", "6条", "7条", "9筒", "9筒"],
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "que_by_seat": {"left": "条", "top": "条", "right": "万"},  # 两家(左右)要万
        "river": {
            "left": ["1筒", "2筒", "5万", "6万", "9万"],
            "top": ["1万", "2万", "3万", "4万", "5万"],
            "right": ["7万"],  # 别家打出 7万
            "center": [],
        },
        "remaining": "30",
    }
    print("=== 读别家打 7万 ===")
    r = read_discard(rec, "right", "7万")
    for k in ("forms", "best", "structure", "facts", "action_hint"):
        print(" ", k, "=", r[k])
    print("=== 杠牌可等性（我握888万，别家打7万）===")
    print(" ", gang_waitable(rec, "right", "7万"))
