# -*- coding: utf-8 -*-
"""做牌目标推断 (goal inference) —— 回应用户 2026-12-06 的关键洞见：

  "每个人拿到牌最终都是要胡的，做大牌还是做平胡，通过他打的牌都能读出来。"

为什么这一层重要：目标 → 手牌结构 → 听牌范围。读出"做大/做平"，
就能把 wait_infer 枚举出的和牌形按目标收窄，点炮赔付也按目标加权。

四个目标（血战无字牌，只有万筒条）：
  qing    清一色/大牌   —— 弃牌高度集中在"某一门"，把另一门也打光，只留一门
  pung    碰碰胡/大牌   —— 碰杠副露多、门分散、拆搭保对子
  qidi    七对/大牌     —— 无碰、弃牌多单张、留对子
  flat    平胡/求快     —— 副露少、两门都打、早期打孤张边张求早日听牌

核心方法（不拍"碰2次=大牌"这种死规则）：
  1) 证据层：从他实际打出的牌算门集中度/副露结构/中张保留——"他打了什么就是不要什么"
  2) 反事实层：用我们自己的做牌引擎采样"若他在做目标T，理性玩家会保留什么手、
     会打哪张"，把预测的弃牌分布跟他真实牌河比对，吻合才采信。

信息边界（隐私红线）：只用明牌——四家牌河/副露/定缺 + 自己手牌。绝不读暗牌。
牌编码：0-8万 9-17筒 18-26条。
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
            k = str(m.get("kind", "pong")).lower() if isinstance(m, dict) else "pong"
            if t:
                out.append((ti(str(t)), "gang" if ("gang" in k or "kong" in k or "杠" in k) else "pong"))
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# 证据层：从他实际打出的牌读出做牌目标。"他打了什么就说明他不要什么"。
# ---------------------------------------------------------------------------
def _evidence(rec, seat):
    river = _river(rec, seat)
    melds = _melds(rec, seat)
    que = _seat_que(rec, seat)
    n = len(river)
    if n < 3:
        return None

    # 时序：早期弱、中后期强（用户："早上打的在往听牌靠，真正看中后期"）
    mid = n / 2.0
    early = [t for k, t in enumerate(river) if k < mid]
    late = [t for k, t in enumerate(river) if k >= mid]

    # 非缺门（血战缺一门，剩两门）。清一色=把其中一门也打光，只留一门。
    suits = [i for i in range(3) if i != que] if que is not None else [0, 1, 2]
    late_cnt = Counter(t // 9 for t in late)
    late_nonque = sum(late_cnt[s] for s in suits)
    # 门集中度：非缺的两门里，弃牌最集中在哪门
    skew = (max((late_cnt[s] for s in suits), default=0) / float(late_nonque)) if late_nonque else 0.0

    # 主门 = 非缺门里被弃最少的那门（他一直留着的门）
    main_suit = None
    if len(suits) >= 2 and late_nonque >= 3:
        main_suit = min(suits, key=lambda s: late_cnt[s])
    # 副露集中在哪门
    meld_suits = Counter(t // 9 for t, k in melds)
    meld_main = meld_suits.most_common(1)[0][0] if meld_suits else None
    pung_n = len(melds)

    # 中张保留：做大牌（碰碰/七对）打幺九留中张；求快也打孤张，但伴随门均衡
    def yaojiu_ratio(arr):
        if not arr:
            return 0.0
        return sum(1 for t in arr if t % 9 in (0, 8)) / float(len(arr))

    yj_late = yaojiu_ratio(late)
    # 弃牌里"对子/搭子"痕迹：相邻靠张比例（高=在拆搭，低=打孤张）
    pairs_adj = 0
    st = set(t % 9 for t in late)
    for a in st:
        if (a + 1) in st or (a + 2) in st:
            pairs_adj += 1

    return {
        "n": n, "que": que, "late_n": len(late), "skew": round(skew, 3),
        "main_suit": main_suit, "meld_main": meld_main, "pung_n": pung_n,
        "meld_suits": dict(meld_suits), "yj_late": round(yj_late, 3),
        "pairs_adj": pairs_adj, "late_cnt": {SUITS[s]: late_cnt[s] for s in suits},
        "early_n": len(early),
    }


def _score_goals(ev):
    """把证据打分到四个目标（0~100）。每项都是可解释的证据。"""
    g = {k: [] for k in ("qing", "pung", "qidi", "flat")}
    skew = ev["skew"]
    late_n = ev["late_n"]
    main = ev["main_suit"]
    meltmain = ev["meld_main"]
    pung_n = ev["pung_n"]
    yj = ev["yj_late"]

    # --- 清一色：中后期把一门打光（门集中度高）+ 副露集中一门 ---
    if late_n >= 4 and skew >= 0.62:
        g["qing"].append(("中后期%d张牌%.0f%%集中在同一门" % (late_n, skew * 100),
                          int((skew - 0.5) * 120)))
        if main is not None:
            g["qing"].append(("主门留在%s（一直没打）" % SUITS[main], 18))
    if meltmain is not None and pung_n >= 1 and (main is None or meltmain == main):
        g["qing"].append(("%d次副露全是%s门" % (pung_n, SUITS[meltmain]), 26 + 8 * (pung_n - 1)))

    # --- 碰碰胡：碰杠多、门分散、打幺九留中张对子 ---
    if pung_n >= 2:
        g["pung"].append(("碰/杠%d次，对子刻子多" % pung_n, min(78, 26 * pung_n)))
    if pung_n >= 1 and len(ev["meld_suits"]) >= 2:
        g["pung"].append(("副露分散在两门，不像清一色", 16))
    if yj >= 0.45 and late_n >= 5:
        g["pung"].append(("中后期打幺九%.0f%%，留中张成对" % (yj * 100), 18))

    # --- 七对：无碰 + 弃牌多单张 + 留对子（信号弱，上限低）---
    if pung_n == 0 and ev["n"] >= 8:
        g["qidi"].append(("一直没碰（七对不能碰）", 24))
    if ev["pairs_adj"] <= 1 and late_n >= 6:
        g["qidi"].append(("弃牌几乎不靠张，像在留对子拆搭", 14))

    # --- 平胡：副露少、两门都打（不集中）、早期打孤张求快 ---
    if pung_n <= 1:
        g["flat"].append(("副露仅%d次，没做大牌架势" % pung_n, 20))
    if late_n >= 4 and skew < 0.55:
        g["flat"].append(("两门都在打（门不集中%.0f%%），没清门" % (skew * 100), 24))
    if ev["early_n"] >= 4 and yj >= 0.4:
        g["flat"].append(("早期打幺九孤张，求快听牌", 12))

    scores = {}
    for k, items in g.items():
        scores[k] = {
            "score": min(100, sum(p for _, p in items)),
            "evidence": [{"text": t, "pts": p} for t, p in items],
        }
    return scores


# ---------------------------------------------------------------------------
# 反事实层：用我们自己的做牌引擎，采样"若他在做目标T，理性玩家会打什么牌"，
# 再跟他真实牌河比对。吻合度作为对证据层的验证/修正。
# ---------------------------------------------------------------------------
def _goal_shanten(counts, melds_n, goal, main_suit, eng):
    """目标约束下的向听数（越小越接近听牌）。"""
    if goal == "qing":
        # 清一色：只认主门，其它门当废张
        if main_suit is None:
            return 9
        c = [0] * 27
        for i in range(9):
            c[main_suit * 9 + i] = counts[main_suit * 9 + i]
        return eng.shanten_normal(c, melds_n, None)
    if goal == "pung":
        # 碰碰胡：4组刻子+1将
        sets = min(4, sum(x // 3 for x in counts) + melds_n)
        pairs = sum(1 for x in counts if x >= 2)
        return max(0, 4 - sets) + max(0, 1 - pairs)
    if goal == "qidi":
        if melds_n > 0:
            return 9
        return eng.shanten_chiitoi(counts, melds_n, None)
    return eng.shanten_normal(counts, melds_n, None)  # flat


def _counterfactual(rec, seat, goal, main_suit, ev, samples, eng, seen, rng):
    """采样合理手 → 预测理性弃牌分布 → 跟真实牌河比对，返回吻合度0~1。"""
    que = ev["que"]
    melds_n = len(_melds(rec, seat))
    hand_n = 13 - 3 * melds_n
    if hand_n <= 0:
        return 0.0
    # 候选池：未见牌，排除缺门。按目标偏向加权——清一色主门多抽，
    # 否则均匀抽13张凑不出清一色手，反事实样本恒为0（踩过坑）。
    pool = []
    for i in range(27):
        if que is not None and i // 9 == que:
            continue
        avail = max(0, 4 - seen[i])
        if avail <= 0:
            continue
        w = avail
        if goal == "qing" and main_suit is not None:
            w = avail * (5 if i // 9 == main_suit else 1)
        elif goal in ("pung", "qidi"):
            w = avail * (3 if avail >= 2 else 1)
        pool.extend([i] * int(w))
    if len(pool) < hand_n:
        return None

    predicted = Counter()
    plausible = 0
    for _ in range(samples):
        hand = rng.sample(pool, hand_n)
        cnt = [0] * 27
        for t in hand:
            cnt[t] += 1
        sh = _goal_shanten(cnt, melds_n, goal, main_suit, eng)
        if sh > 3:  # 理性玩家不会留离目标太远的手（放宽到3，保证有样本）
            continue
        plausible += 1
        # 打哪张？打掉后目标向听最小的那张（多张并列时随机取一张，近似理性选择）
        best = []
        best_sh = 99
        for t in set(hand):
            cnt[t] -= 1
            s2 = _goal_shanten(cnt, melds_n, goal, main_suit, eng)
            cnt[t] += 1
            if s2 < best_sh:
                best_sh, best = s2, [t]
            elif s2 == best_sh:
                best.append(t)
        for t in best:
            predicted[t] += 1.0 / len(best)

    if plausible < 5 or not predicted:
        return None   # 样本不足：佐证不可用，不做任何调节（绝不砍明牌铁证）
    # 比"门分布"而非"具体哪张"：具体牌命中率天然极低（27选1），
    # 但"他打的牌集中在哪门"是稳定信号，正好对应清一色/碰碰的读牌逻辑。
    pred_suit = [0.0, 0.0, 0.0]
    total_pred = sum(predicted.values()) or 1
    for t, c in predicted.items():
        pred_suit[t // 9] += c / total_pred
    river = _river(rec, seat)
    if not river:
        return 0.0
    n = len(river)
    real_suit = [0.0, 0.0, 0.0]
    for k, t in enumerate(river):
        w = 0.15 + 0.85 * ((k / float(max(1, n - 1))) ** 2)
        real_suit[t // 9] += w
    rs = sum(real_suit) or 1
    # 余弦相似度 = 预测门分布与真实门分布的吻合度
    dot = sum(pred_suit[i] * real_suit[i] / rs for i in range(3))
    pn = sum(x * x for x in pred_suit) ** 0.5
    rn = sum((x / rs) ** 2 for x in real_suit) ** 0.5
    return round(dot / (pn * rn) if pn * rn else 0.0, 3)


def _visible_counts(rec):
    seen = [0] * 27

    def add(tiles, n=1):
        for t in tiles:
            if 0 <= t < 27:
                seen[t] += n

    add([ti(x) for x in (rec.get("hand") or []) if str(x).strip() and str(x).strip()[0] in "123456789"])
    for seat in ("self", "left", "top", "right"):
        for t, k in _melds(rec, seat):
            add([t], 4 if k == "gang" else 3)
    for seat in ("left", "top", "right", "center"):
        add(_river(rec, seat) if seat != "center" else
            [ti(x) for x in ((rec.get("river") or {}).get("center") or [])
             if str(x).strip() and str(x).strip()[0] in "123456789"])
    return seen


def infer_seat(rec, seat="right", deep=True, samples=110, seed=17):
    """推断单家做牌目标。

    返回 dict:
      ok, seat, que, main_goal{key,name,big,score}, big_or_fast,
      goals[{key,name,big,score,evidence,cf}], evidence_text
    """
    ev = _evidence(rec, seat)
    if not ev:
        return {"ok": False, "seat": seat, "reason": "牌河过短"}
    scores = _score_goals(ev)
    seen = _visible_counts(rec)
    eng = _engine() if deep else None
    rng = random.Random(seed + {"left": 0, "top": 3, "right": 7}.get(seat, 0))

    NAMES = {"qing": "清一色", "pung": "碰碰胡", "qidi": "七对", "flat": "平胡/求快"}
    BIG = {"qing": True, "pung": True, "qidi": True, "flat": False}
    goals = []
    for k in ("qing", "pung", "qidi", "flat"):
        s = scores[k]
        cf = None
        if deep:
            cf = _counterfactual(rec, seat, k, ev["main_suit"] if k == "qing" else ev["meld_main"],
                                 ev, samples, eng, seen, rng)
            # 反事实是佐证，不是否决票：证据为主，吻合度只做温和调节（0.85~1.15）。
            # 样本不足(cf=None)时完全不调节——绝不砍明牌铁证（早期踩过坑）。
            cf_boost = (0.85 + 0.3 * cf) if cf is not None else 1.0
            s["score"] = round(min(100, s["score"] * cf_boost))
        goals.append({"key": k, "name": NAMES[k], "big": BIG[k],
                      "score": s["score"], "evidence": s["evidence"], "cf": cf})

    goals.sort(key=lambda x: -x["score"])
    top = goals[0]
    big_score = sum(x["score"] for x in goals if x["big"])
    flat_score = next(x["score"] for x in goals if x["key"] == "flat")
    big_or_fast = "做大" if big_score >= flat_score else "做平/求快"

    return {
        "ok": True, "seat": seat, "que": ev["que"],
        "main_goal": {"key": top["key"], "name": top["name"], "big": top["big"], "score": top["score"]},
        "big_or_fast": big_or_fast,
        "big_score": big_score, "flat_score": flat_score,
        "main_suit": ev["main_suit"],
        "goals": goals,
        "evidence_text": build_text(top),
        "river_n": ev["n"], "pung_n": ev["pung_n"],
    }


def build_text(goal):
    """把证据拼成一句人话。"""
    evs = goal.get("evidence") or []
    if not evs:
        return "%s：明牌暂不足以判断" % goal["name"]
    head = "他像在做%s：" % goal["name"]
    return head + "；".join(x["text"] for x in evs[:3])


def infer_all(rec, deep=True, samples=110):
    out = {"ok": True, "seats": {}}
    for s in ("left", "top", "right"):
        out["seats"][s] = infer_seat(rec, s, deep=deep, samples=samples)
    return out


if __name__ == "__main__":
    rec = {
        "hand": ["5万", "5万", "8万", "2筒", "3筒", "4筒", "7万", "8万"],
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "que_by_seat": {"left": "筒", "top": "万", "right": "筒"},
        "river": {
            # 上家：中后期筒打光、留条 → 像清一色条
            "left": ["1筒", "2筒", "3筒", "4筒", "5筒", "6筒", "7筒", "8筒",
                     "1条", "3条", "5条", "7条", "9条", "2条", "4条"],
            # 对家：碰两把、万条都碰 → 像碰碰胡
            "top": ["1万", "2万", "3万", "1条", "2条", "3条", "5万", "7万", "9条", "6条"],
            # 下家：两门都打、副露少 → 平胡求快
            "right": ["1万", "9万", "2筒", "8筒", "3条", "7条", "5万", "4筒", "1条", "6万"],
        },
    }
    for deep in (False, True):
        print("=== deep=%s ===" % deep)
        r = infer_all(rec, deep=deep)
        for s in ("left", "top", "right"):
            d = r["seats"][s]
            print(" %s 缺%s → %s / %s | 主目标:%s(%s)" % (
                s, SUITS[d["que"]] if d["que"] is not None else "?",
                d.get("big_or_fast"), d["main_goal"]["name"],
                d["main_goal"]["name"], d["main_goal"]["score"]))
            print("   ", " ".join("%s:%s%s" % (g["name"], g["score"], "(cf%s)" % g["cf"] if g["cf"] is not None else "") for g in d["goals"]))
            print("   ", d["evidence_text"])
