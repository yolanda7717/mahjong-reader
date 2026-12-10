# -*- coding: utf-8 -*-
"""策略自适应 (strategy adapt) —— 回应用户 2026-12-06 的闭环洞见：

  "有一家在做碰碰胡，我们胡的牌可能他家里拿了2个，那我们就可以换听口。
   什么时候做大，什么时候快跑，不都自然而然出来了吗？"

这是把"读对手目标"反哺到"我自己的做牌"的一层。核心两步：

1) 对手暗持估计：给定对手的做牌目标，用我们自己的引擎采样"他在做这个目标时
   会保留什么手"，统计每种牌他手里平均捏几张 E[holds]。
   —— 这是从明牌采样的推断，不是读暗牌（隐私红线内）。

2) 有效张修正：我原本以为某张牌还剩 4-已见 张，但对手暗持吃掉了几张，
   我真正还能摸到的 = 4 - 已见 - Σ对手暗持。据此：
     · 换听口：某个听口方向的牌被对手捏住 → 有效张骤降 → 换到更干净的方向
     · 做大/快跑：我要做大的门若有对手同门做大（抢张）→ 快跑；门干净→做大

全部用统一口径现场算，不拍"碰2次=大牌"这种死规则。

牌编码 0-8万 9-17筒 18-26条。
"""
import sys
import os
import random
from collections import Counter

SUITS = ("万", "筒", "条")
_BASE = {"万": 0, "筒": 9, "条": 18}


def ti(name):
    s = str(name).strip()
    if len(s) < 2 or s[0] not in "123456789" or s[1] not in _BASE:
        raise ValueError("非法牌名: %r" % (name,))
    return _BASE[s[1]] + int(s[0]) - 1


def tn(i):
    return "%d%s" % (i % 9 + 1, SUITS[i // 9])


def _engine():
    here = os.path.dirname(os.path.abspath(__file__))
    mjtest = os.path.join(here, "mjtest")
    if mjtest not in sys.path:
        sys.path.insert(0, mjtest)
    import engine
    return engine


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


def _melds(rec, seat):
    out = []
    for m in ((rec.get("melds") or {}).get(seat) or []):
        try:
            t = m.get("tile") if isinstance(m, dict) else None
            if t:
                out.append(ti(str(t)))
        except Exception:
            pass
    return out


def _visible_counts(rec):
    seen = [0] * 27

    def add(tiles, n=1):
        for t in tiles:
            if 0 <= t < 27:
                seen[t] += n

    add([ti(x) for x in (rec.get("hand") or []) if str(x).strip() and str(x).strip()[0] in "123456789"])
    for seat in ("self", "left", "top", "right"):
        for t in _melds(rec, seat):
            add([t], 3)
    for seat in ("left", "top", "right", "center"):
        for x in ((rec.get("river") or {}).get(seat) or []):
            s = str(x).strip()
            if s and s[0:1] in "123456789" and len(s) >= 2 and s[1] in "万筒条":
                add([ti(s)])
    return seen


# ---------------------------------------------------------------------------
# 1) 对手暗持估计：他做这个目标，手里平均捏着每种牌几张
# ---------------------------------------------------------------------------
def _goal_shanten(cnt, melds_n, goal, main_suit, eng):
    if goal == "qing":
        if main_suit is None:
            return 9
        c = [0] * 27
        for i in range(9):
            c[main_suit * 9 + i] = cnt[main_suit * 9 + i]
        return eng.shanten_normal(c, melds_n, None)
    if goal == "pung":
        sets = min(4, sum(x // 3 for x in cnt) + melds_n)
        pairs = sum(1 for x in cnt if x >= 2)
        return max(0, 4 - sets) + max(0, 1 - pairs)
    if goal == "qidi":
        if melds_n > 0:
            return 9
        return eng.shanten_chiitoi(cnt, melds_n, None)
    return eng.shanten_normal(cnt, melds_n, None)


def estimate_opp_holds(rec, seat, goal_key, main_suit, seen, samples=140, seed=17):
    """采样对手合理手牌 → 每种牌他手里平均几张。明牌采样，不读暗牌。"""
    que = _seat_que(rec, seat)
    melds_n = len(_melds(rec, seat))
    hand_n = 13 - 3 * melds_n
    if hand_n <= 0:
        return None
    eng = _engine()
    # 按目标偏向建采样池：既然已推断他在做清一色主门，就应多抽那门的牌，
    # 否则均匀抽13张几乎不可能凑出"清一色手"，反事实样本恒为0（踩过坑）。
    pool = []
    for i in range(27):
        if que is not None and i // 9 == que:
            continue
        avail = max(0, 4 - seen[i])
        if avail <= 0:
            continue
        w = avail
        if goal_key == "qing" and main_suit is not None:
            w = avail * (5 if i // 9 == main_suit else 1)
        elif goal_key == "pung":
            w = avail * (3 if avail >= 2 else 1)   # 对子倾向：还有≥2张的牌多抽
        elif goal_key == "qidi":
            w = avail * (3 if avail >= 2 else 1)
        pool.extend([i] * int(w))
    if len(pool) < hand_n:
        return None
    rng = random.Random(seed + {"left": 0, "top": 3, "right": 7}.get(seat, 0) + 101)
    holds = Counter()
    n_ok = 0
    for _ in range(samples):
        hand = rng.sample(pool, hand_n)
        cnt = [0] * 27
        for t in hand:
            cnt[t] += 1
        if _goal_shanten(cnt, melds_n, goal_key, main_suit, eng) > 3:
            continue
        n_ok += 1
        for t, c in enumerate(cnt):
            if c:
                holds[t] += c
    if n_ok < 5:
        # 兜底：目标偏向的简化暗持估计——未见牌按剩余比例分给对手，
        # 目标门/对子牌加权。宁可给个粗估，也不让换听口完全失灵。
        return _fallback_holds(goal_key, main_suit, seen, que, hand_n)
    return {t: round(holds[t] / float(n_ok), 2) for t in range(27) if holds[t] > 0.05}


def _fallback_holds(goal_key, main_suit, seen, que, hand_n):
    unseen = []
    for i in range(27):
        if que is not None and i // 9 == que:
            continue
        w = max(0, 4 - seen[i])
        if goal_key == "qing" and main_suit is not None and i // 9 == main_suit:
            w *= 4
        elif goal_key in ("pung", "qidi") and max(0, 4 - seen[i]) >= 2:
            w *= 2
        unseen.extend([i] * w)
    if not unseen:
        return None
    rng = random.Random(2026)
    hand = rng.sample(unseen, min(hand_n, len(unseen)))
    c = Counter(hand)
    return {t: round(c[t] / float(len(hand)) * hand_n, 2) for t in c}


# ---------------------------------------------------------------------------
# 2) 有效张 + 换听口 + 做大/快跑
# ---------------------------------------------------------------------------
def _ukeire_of(hand_idx, melds_n, que, eff_avail, eng):
    """给定手牌(13张)和'有效余牌'，返回(进张有效张数, 有效进张牌列表, 向听)。"""
    cnt = [0] * 27
    for t in hand_idx:
        cnt[t] += 1
    sh = eng.shanten_normal(cnt, melds_n, que)
    good = []
    eff_total = 0
    for t in range(27):
        if que is not None and t // 9 == que:
            continue
        if eff_avail[t] <= 0:
            continue
        cnt[t] += 1
        s2 = eng.shanten_normal(cnt, melds_n, que)
        cnt[t] -= 1
        if s2 < sh:
            eff_total += eff_avail[t]
            good.append(t)
    return eff_total, good, sh


def analyze(rec, goal_info=None, samples=120):
    """主接口：把对手目标反哺到我的做牌。

    返回 dict:
      ok, opp_holds{seat:{tile:count}}, eff_alive[27],
      switch_waits[{drop, raw_ukeire, eff_ukeire, lost, note}],  # 换听口分析
      best_drop, strategy{stance, reason, big_suit, scores}, notes
    """
    eng = _engine()
    hand = [ti(x) for x in (rec.get("hand") or []) if str(x).strip() and str(x).strip()[0] in "123456789"]
    if len(hand) < 2:
        return {"ok": False, "reason": "手牌不足"}
    seen = _visible_counts(rec)
    q = rec.get("que")
    if isinstance(q, dict):
        q = q.get("suit") or q.get("name")
    que = SUITS.index(str(q)[0]) if q and str(q)[0] in SUITS else None
    melds_n = len((rec.get("melds") or {}).get("self") or (rec.get("melds") or {}).get("center") or [])

    # 对手目标（缺省自己算）
    if not goal_info:
        try:
            import goal_infer as _gi
            goal_info = _gi.infer_all(rec, deep=False)
        except Exception:
            goal_info = None

    # 1) 每家暗持期望
    opp_holds = {}
    if goal_info and goal_info.get("ok"):
        for s in ("left", "top", "right"):
            gd = (goal_info.get("seats") or {}).get(s) or {}
            gk = gd.get("main_goal", {}).get("key")
            if not gk:
                continue
            ms = gd.get("main_suit")
            h = estimate_opp_holds(rec, s, gk, ms if gk == "qing" else None, seen, samples=samples)
            if h:
                opp_holds[s] = h

    # 2) 有效余牌：4 - 已见 - 对手暗持（对手手里=我看不到但也不可能摸到的牌）
    eff = [0] * 27
    for i in range(27):
        blocked = sum(h.get(i, 0) for h in opp_holds.values())
        eff[i] = max(0, min(4, 4 - seen[i]) - blocked)
        if que is not None and i // 9 == que:
            eff[i] = 0

    # 3) 换听口：对每个候选弃牌，算打后有效进张 vs 名义进张
    switches = []
    raw_seen_left = [max(0, 4 - seen[i]) for i in range(27)]
    if que is not None:
        for i in range(27):
            if i // 9 == que:
                raw_seen_left[i] = 0
    for d in sorted(set(hand)):
        left = list(hand)
        left.remove(d)
        raw_n, _, sh = _ukeire_of(left, melds_n, que, raw_seen_left, eng)
        eff_n, good, _ = _ukeire_of(left, melds_n, que, eff, eng)
        if sh > 2:
            continue
        lost = raw_n - eff_n
        note = ""
        if lost >= 2:
            # 找出被对手捏住的具体进张
            eaten = [(tn(t), sum(h.get(t, 0) for h in opp_holds.values()))
                     for t in range(27) if raw_seen_left[t] > 0 and eff[t] < raw_seen_left[t]
                     and sum(h.get(t, 0) for h in opp_holds.values()) >= 0.8]
            eaten.sort(key=lambda x: -x[1])
            if eaten:
                note = "想要的%s被对手捏着" % "、".join("%s(≈%.0f张)" % (a, b) for a, b in eaten[:2])
        switches.append({"drop": tn(d), "idx": d, "raw_ukeire": raw_n,
                         "eff_ukeire": eff_n, "lost": round(lost, 1), "note": note,
                         "good": [tn(t) for t in good]})
    switches.sort(key=lambda x: (-x["eff_ukeire"], x["lost"]))
    best_drop = switches[0]["drop"] if switches else None

    # 4) 做大/快跑：我要做大的门 vs 对手同门做大（抢张）+ 门流通
    my_suit_count = [0, 0, 0]
    for t in hand:
        my_suit_count[t // 9] += 1
    big_suit = None
    for s in sorted(range(3), key=lambda x: -my_suit_count[x]):
        if que is not None and s == que:
            continue
        big_suit = s
        break
    opp_big_same = 0
    risk = 0.0
    if goal_info and goal_info.get("ok"):
        for s in ("left", "top", "right"):
            gd = goal_info["seats"][s]
            mg = gd.get("main_goal", {})
            if mg.get("big") and mg.get("key") in ("qing", "pung"):
                # 做清一色同门 = 直接抢我张；碰碰胡 = 满场捏对子，我做大也被卡
                if mg.get("key") == "qing" and gd.get("main_suit") == big_suit:
                    opp_big_same += 1
                    risk += 0.4
                elif mg.get("key") == "pung":
                    risk += 0.25
    eff_big = sum(eff[big_suit * 9:(big_suit + 1) * 9]) if big_suit is not None else 0
    # 做大收益 ∝ 我主门有效张 × (1-抢张风险)；快跑收益 ∝ 整体进张速度
    big_score = round(eff_big * (1 - min(0.9, risk)))
    flat_score = round(sum(eff) * 0.55)
    stance = "做大" if big_score > flat_score and opp_big_same == 0 else "快跑/稳攻"
    if big_score > flat_score and opp_big_same == 0:
        reason = "主门%s还有%d张有效牌、无人同门抢张 → 可以做大" % (SUITS[big_suit], eff_big)
    elif opp_big_same:
        reason = "%d家同门做大抢张，我做大牌被卡 → 快跑求速胡" % opp_big_same
    else:
        reason = "别家做大牌满场捏对子，点炮赔付高 → 快跑平胡、避大牌"

    return {
        "ok": True,
        "opp_holds": {s: {tn(t): c for t, c in sorted(h.items()) if c >= 0.5}
                      for s, h in opp_holds.items()},
        "eff_alive_n": int(sum(eff)),
        "nominal_alive_n": int(sum(max(0, 4 - seen[i]) for i in range(27)
                                   if que is None or i // 9 != que)),
        "switch_waits": switches[:8],
        "best_drop": best_drop,
        "strategy": {"stance": stance, "reason": reason,
                     "big_suit": SUITS[big_suit] if big_suit is not None else None,
                     "big_score": big_score, "flat_score": flat_score,
                     "opp_big_same": opp_big_same, "risk": round(risk, 2)},
        "notes": "对手暗持由明牌目标采样推断（不读暗牌）：他做碰碰胡就多捏对子、"
                 "做清一色就多捏主门牌，据此把'我以为还剩'修正成'我真能摸到'。",
    }


if __name__ == "__main__":
    import goal_infer as gi
    rec = {
        "hand": ["5万", "5万", "6万", "7万", "8万", "8万", "2筒", "3筒", "4筒", "7筒", "7筒", "1万", "9万"],
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "que_by_seat": {"left": "筒", "top": "万", "right": "筒"},
        "que": "条",
        "river": {
            "left": ["1筒", "2筒", "3筒", "4筒", "5筒", "6筒", "7筒", "8筒",
                     "1条", "3条", "5条", "7条", "9条", "2条", "4条"],
            "top": ["1万", "2万", "3万", "1条", "2条", "3条", "5万", "7万", "9条", "6条"],
            "right": ["1万", "9万", "2筒", "8筒", "3条", "7条", "5万", "4筒", "1条", "6万"],
        },
    }
    gi_info = gi.infer_all(rec, deep=False)
    r = analyze(rec, gi_info)
    print("对手暗持(推断):")
    for s, h in r["opp_holds"].items():
        print(" ", s, h)
    print("名义剩余", r["nominal_alive_n"], "→ 有效剩余", r["eff_alive_n"])
    print("\n换听口分析(按有效进张排序):")
    for w in r["switch_waits"]:
        print("  打%s 名义%d→有效%d 损失%s %s" % (
            w["drop"], w["raw_ukeire"], w["eff_ukeire"], w["lost"], w["note"]))
    print("\n策略:", r["strategy"])
