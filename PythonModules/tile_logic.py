# -*- coding: utf-8 -*-
"""牌理层：把老师「更早那批」四川麻将课(2026-11-20/21 硬字幕)里、
引擎还没有的三条心法算法化。所有量都来自引擎真实计算，只读明牌，不读暗牌。

课程原话(02_字幕底稿，19-40-36 / L27_44 / L20_26_v2)：
  - "机遇牌起手就很好，天生是做大胡的牌……往往决定整体胜负的就是这种机遇牌"
    "做小牌跟可塑牌的时候技术上有失误也是不要紧的……机遇牌失误了就会对胜负有很大影响"
      → 牌型先分三类：小牌 / 可塑牌 / 机遇牌。做大只该发生在机遇牌上。
  - "有90%以上的牌局都是属于无局求快的，只有10%的牌局是属于有局求大的"
      → 求快是底座；做大要有硬门槛，不能 big_score 略高就切。
  - "中局之前就碰了两三对，非常容易下叫；手上只剩4张时很容易做成金钩钓 → 必须防守"
  - "碰牌是一种进攻手段，不碰则是防守……碰牌并没有使你的手牌前进一步就违反快速原则"
      → 前进原则：任何动作要让向听真的下降。

已有、不重复：引擎 tile_value(金三银七/序数价值)、suji_of+tile_danger(筋线)、
point_potential(集中度+对子+根)、route_qing(清一色判定)已经覆盖课程这两条，直接用。

回退：环境变量 MJ_TILELOGIC=0 关闭；本模块被 race.set_tone 以"锦上添花"方式消费，
关掉后系统退回原来的 pure big/flat 定调，不破坏既有结论(含 d06)。
"""
import os

_BASE = {"万": 0, "筒": 9, "条": 18}


def _ti(name):
    s = str(name).strip()
    if len(s) >= 2 and s[0] in "123456789" and s[1] in _BASE:
        return _BASE[s[1]] + int(s[0]) - 1
    return None


def _counts(hand):
    c = [0] * 27
    for x in hand or []:
        t = _ti(x)
        if t is not None:
            c[t] += 1
    return c


def _engine():
    import sys, os
    root = os.path.dirname(os.path.abspath(__file__))
    mt = os.path.join(root, "mjtest")
    for p in (root, mt):
        if p not in sys.path:
            sys.path.insert(0, p)
    import engine
    return engine


# 权威番型表(来自 scoring.py 修正说明v5)的"做大目标形"模板。
# 每项 = (目标牌型名, 14张完成的番型倍数 mult, 该形的结构特征)。
# 倍数不是我拍的——由 scoring.score 真算这些模板得到，见 _FAN_TABLE 生成处。
_FAN_TEMPLATES = [
    # (name, 完成形 tiles-str, kind)。不传 que —— 让 scoring 按花色数自己判清一色/清对，
    # 否则给模板塞个 que 会触发"含缺门=花猪"把番算成 0。
    ("清龙七对", "11112233445566p", "qing7"),
    ("将七对",   "112233445566m77p", "jiang7"),
    ("清对",     "222333444555m66m", "qingpung"),
    ("清七对",   "11223344556677p", "qing7"),
    ("碰碰胡",   "333555888m222p55p", "pung"),
    ("清一色",   "123456789m123m99m", "qing"),
    ("七对",     "112233445566m77p", "qidui"),
    ("全幺九",   "123789m123789p99m", "yaojiu"),
    ("将对",     "222m333m444m555m22p", "jiang"),
    ("一条龙",   "123456789m123p55p", "dragon"),
]
_FAN_TABLE = None


def _fan_table():
    """用真实 scoring.score 算每个做大目标形的番数/倍数(只读一次)。"""
    global _FAN_TABLE
    if _FAN_TABLE is not None:
        return _FAN_TABLE
    try:
        import scoring as _sc
        tbl = []
        for name, s, kind in _FAN_TEMPLATES:
            r = _sc.score(_sc.parse_tiles(s))
            tbl.append({"name": name, "fan": r.get("fan", 0),
                        "mult": r.get("mult", 1) or 1, "kind": kind,
                        "counts": _counts_from_tilestr(s)})
        _FAN_TABLE = tbl
    except Exception:
        _FAN_TABLE = []
    return _FAN_TABLE


def _counts_from_tilestr(s):
    import re
    c = [0] * 27
    for num, suit in re.findall(r"(\d+)([mps])", s):
        base = {"m": 0, "p": 9, "s": 18}[suit]
        for ch in num:
            c[base + int(ch) - 1] += 1
    return c


def _shape_fit(c, target, que):
    """当前手牌对某个'做大目标形'的贴合度：每张目标牌我有几张(最多4)。
    贴合度 = Σ min(我持有, 目标需要) / 目标总张数(14)。越接近1越像在做这个形。"""
    need = 0
    have = 0
    for t in range(27):
        if que is not None and t // 9 == que:
            continue
        want = target[t]
        if want <= 0:
            continue
        need += want
        have += min(c[t], want)
    return (have / float(need)) if need else 0.0


def classify_hand(hand, que, melds_n=0, remaining=60):
    """牌型三分类：小牌 / 可塑牌 / 机遇牌。

    机遇分用**真实番型表**：对权威做大目标形(清龙七对/清对/碰碰/清一色/七对/
    将对/一条龙…)，算当前手牌对该形的贴合度，按 贴合度^2 × log2(真实倍数) 加权。
    倍数来自 scoring.score 真算(清对32、碰碰16、七对/清一色8…)，不是手数对子拍的。
    这样用户指出的"番型和加番表"全用上：将对/清对/全幺九/七对系/金钩钓均由番型表覆盖。

    返回 dict：kind / opportunity(bool) / score / why / facts
    """
    eng = _engine()
    c = _counts(hand)
    q = que if isinstance(que, int) else {"万": 0, "筒": 1, "条": 2}.get(str(que).strip(), None)
    total = sum(c)
    if total == 0:
        return {"kind": "未知", "opportunity": False, "score": 0, "why": "无手牌", "facts": {}}

    is_qing, main = eng.route_qing(c, melds_n, q)
    sh = eng.shanten(c, melds_n, q)
    pot = eng.point_potential(c, melds_n, q)
    pairs = sum(1 for i in range(27) if c[i] >= 2)
    roots = sum(1 for i in range(27) if c[i] == 4)

    # 非缺门的集中度
    suit = [0, 0, 0]
    for i in range(27):
        if q is not None and i // 9 == q:
            continue
        suit[i // 9] += c[i]
    conc = max(suit) / float(max(1, sum(suit)))

    # 用真实番型表算"机遇分"：最贴合的几个大牌形 × 真实倍数
    tbl = _fan_table()
    fits = []
    score = 0.0
    if tbl:
        for item in tbl:
            fit = _shape_fit(c, item["counts"], q)
            if fit < 0.62:                          # 贴合太低不算——老师"机遇牌起手就好"
                continue
            lg = max(1.0, item["fan"] + 1)          # 番数→权重(平胡也记1)
            contrib = (fit ** 2) * lg
            fits.append((contrib, item["name"], fit, item["mult"]))
        fits.sort(reverse=True)
        # 取前三名贴合且高倍的目标形；倍数越大的形越能称机遇牌
        for contrib, nm, fit, mult in fits[:3]:
            score += contrib
        top = fits[0] if fits else None
        best_name = top[1] if top else None
        best_mult = top[3] if top else 1
        best_fit = top[2] if top else 0
    else:
        best_name, best_mult, best_fit = None, 1, 0

    # 加：非缺门集中度（老师的"主门厚度"）——这也是真实量
    score += conc * 3.0
    score += min(1.5, pot / 6.0)

    reasons = []
    if best_name:
        reasons.append("最近大牌形=%s(×%d,贴合%.0f%%)" % (best_name, best_mult, best_fit * 100))
    if is_qing:
        reasons.append("可做清一色(%s门)" % eng.SUIT_NAMES[main])
    if conc >= 0.7:
        reasons.append("主门集中%.0f%%" % (conc * 100))
    if roots >= 1:
        reasons.append("%d根" % roots)

    # 分类门槛：机遇牌要"起手就好"(贴合高倍大牌形 + 分够高 + 向听不太差)
    big_mult_ok = best_mult >= 8 and best_fit >= 0.62
    if (score >= 6.5 and big_mult_ok and sh <= 2) or (is_qing and sh <= 1 and conc >= 0.85):
        kind, opp = "机遇牌", True
    elif score >= 3.2 or (is_qing and sh <= 3):
        kind, opp = "可塑牌", False
    else:
        kind, opp = "小牌", False

    why = ("%s(机遇分%.1f, %d向听)：" % (kind, score, sh)
           + ("、".join(reasons) if reasons else "无做大底子"))
    return {"kind": kind, "opportunity": opp, "score": round(score, 2),
            "why": why,
            "facts": {"qing": is_qing, "main_suit": main, "conc": round(conc, 2),
                      "pairs": pairs, "roots": roots, "potential": round(pot, 2),
                      "shanten": sh, "best_shape": best_name, "best_mult": best_mult,
                      "best_fit": round(best_fit, 2),
                      "fan_table": [{"name": x[1], "fit": round(x[2], 2), "mult": x[3]}
                                    for x in fits[:5]]}}


# 族12 敌家手牌好坏：老师课(L20_26 47.5-51.5)序盘舍牌顺序 1/9→2/8→4/5/6→3/7，
# "打完 3、4、5、6、7 这样的中章牌，说明手牌最差也是一进听、或已听"。
# 打边章(1/9/2/8)=散张没清完=牌差；打中章(3-7)=敢拆价值高的搭=牌好。金三银七最晚打=最强好信号。
_RANK_SIGN = {1: -2, 9: -2, 2: -1, 8: -1, 4: 1, 5: 1, 6: 1, 3: 2, 7: 2}
_SUIT_CN = {0: "万", 1: "筒", 2: "条"}


def enemy_hand_quality(rec, seat):
    """读敌家 seat 手牌好坏（离听牌远近），只用明牌弃牌。

    判据：
      1) 弃牌牌位：边章(1/9/2/8)=差信号、中章(3-7)=好信号（价值高低）；
      2) 时序：越靠后权重越高——后期还打边章=散张没清完=真差，后期打中章=敢拆好搭=真好；
      3) 拆搭痕迹：同门弃牌含相邻靠张 → 在拆搭 → 牌已成型 → 好。

    返回 ok, seat, quality(好/中/差), score(-2~2), why_short, evidence[]
    """
    river = (rec.get("river") or {}).get(seat) or []
    qb = rec.get("que_by_seat") or {}
    q = qb.get(seat) if isinstance(qb, dict) else None
    que_idx = {"万": 0, "筒": 1, "条": 2}.get(str(q)[0]) if q and str(q)[0] in "万筒条" else None

    disc = []  # (idx, 序数r, 时序k)
    for k, x in enumerate(river):
        t = _ti(x)
        if t is None:
            continue
        if que_idx is not None and t // 9 == que_idx:
            continue
        disc.append((t, t % 9 + 1, k))

    if len(disc) < 2:
        return {"ok": False, "seat": seat, "reason": "非缺门弃牌不足2张"}

    n = len(disc)
    acc = 0.0
    wsum = 0.0
    for t, r, k in disc:
        sign = _RANK_SIGN.get(r, 0)
        w = 0.3 + 0.7 * (k / float(max(1, n - 1)))
        acc += sign * w
        wsum += w
    score = acc / float(wsum) if wsum else 0.0

    # 拆搭痕迹：按门分组，同门"中章(3-7)"弃牌含相邻靠张(差1或2) → 在拆好搭。
    # 边章相邻(如打1万又打2万)是清散张，不算拆搭。
    by_suit = {}
    for t, r, k in disc:
        by_suit.setdefault(t // 9, set()).add(r)
    adj_n = 0
    for s, ranks in by_suit.items():
        mid = [a for a in ranks if 3 <= a <= 7]
        if any((a + 1) in mid or (a + 2) in mid for a in mid):
            adj_n += 1

    last_r = disc[-1][1]
    last_sign = _RANK_SIGN.get(last_r, 0)

    if score > 0.5:
        quality = "好"
    elif score < -0.5:
        quality = "差"
    else:
        quality = "中"

    evidence = []
    if last_sign >= 1:
        evidence.append("最近在打中章%d%s(拆价值高的搭,牌已成型)" % (last_r, _SUIT_CN[disc[-1][0] // 9]))
    elif last_sign <= -1:
        evidence.append("最近在打边章%d%s(散张未清完)" % (last_r, _SUIT_CN[disc[-1][0] // 9]))
    if adj_n >= 1:
        evidence.append("%d门弃牌含相邻靠张(在拆搭)" % adj_n)

    why_short = "打中章拆搭" if last_sign >= 1 else ("打边章散张" if last_sign <= -1 else "弃牌中性")
    return {"ok": True, "seat": seat, "quality": quality,
            "score": round(score, 2), "why_short": why_short, "evidence": evidence}


def enemy_pressure(rec, goals=None):
    """敌家强弱：中局碰2-3对→易下叫/金钩钓→必须防守。

    只用公开信息：副露数(明碰明杠) + 牌河时序(中期还在打生章/中章=牌好)。
    复 goal_infer 的 main_goal 做大标志，不重复推断。
    返回 dict：danger_seats / must_defend / why
    """
    melds = (rec.get("melds") or {})
    river = (rec.get("river") or {})
    turns = sum(len(river.get(s) or []) for s in ("left", "top", "right"))
    mid_game = turns >= 18   # 三家合计出牌≥18 ≈ 每家6巡，进入中局

    danger = []
    why_b = []
    for s in ("left", "top", "right"):
        m = melds.get(s) or []
        n_meld = len(m)
        # 课程："中局之前碰了两三对 → 非常容易下叫；手上剩4张容易金钩钓"
        strong = mid_game and n_meld >= 2
        gd = ((goals or {}).get("seats") or {}).get(s) or {}
        mg = gd.get("main_goal") or {}
        if mg.get("big"):
            strong = True
            why_b.append("%s做大牌(%s)" % (s, mg.get("name") or mg.get("key")))
        # 族12 敌家手牌好坏：打中章拆搭=牌好(最差一进听/已听)→威胁大，也纳入防守。
        hq = enemy_hand_quality(rec, s)
        if hq.get("quality") == "好":
            strong = True
            why_b.append("%s手牌好(%s)" % (s, hq.get("why_short", "打中章拆搭")))
        if strong:
            danger.append(s)
            if n_meld >= 2:
                why_b.append("%s已%d副露" % (s, n_meld))
    return {"danger_seats": danger, "must_defend": bool(danger),
            "mid_game": mid_game,
            "why": ("、".join(why_b) if why_b else "未见明显做强对手")}


def adverse_situation(rec, goals=None, strategy=None):
    """逆风局识别（老师 L27_44 3444-3612）。

    定义：2V1V1 缺门被动（自己和一家缺门相同、另两家缺门不同 → 自家两门三家都要）
    ＋ 手牌质量差/进章困难 ＋ 桌面上有人做大牌 → 进入逆风局。
    五特征：起手544成牌对子少 / 打缺困难 / 进章不佳 / 下叫难易点炮 / 他家做大牌。
    应对：目标少输不突围 —— 扣生章、不乱碰动章、烂牌划水。

    返回 adverse(bool) + level + score + features[] + advice[]
    """
    from collections import Counter

    # 1) 2V1V1 缺门被动
    qb = rec.get("que_by_seat") or {}
    my_q = rec.get("que")
    if isinstance(my_q, dict):
        my_q = my_q.get("suit") or my_q.get("name")
    my_q = str(my_q)[0] if my_q else None
    que_list = []
    for s, q in qb.items():
        if q and str(q)[0] in "万筒条":
            que_list.append(str(q)[0])
    if my_q in "万筒条":
        que_list.append(my_q)
    cnt = Counter(que_list)
    others = [k for k in "万筒条" if k != my_q]
    passive_que = (my_q is not None
                   and cnt.get(my_q, 0) >= 2
                   and len(others) == 2
                   and cnt.get(others[0], 0) == 1
                   and cnt.get(others[1], 0) == 1)

    # 2) 手牌质量差：向听数 >= 3
    hand = [x for x in (rec.get("hand") or [])
            if str(x).strip() and str(x).strip()[0] in "123456789"]
    sh = 9
    try:
        eng = _engine()
        c = _counts(hand)
        melds_n = len((rec.get("melds") or {}).get("self")
                      or (rec.get("melds") or {}).get("center") or [])
        que_idx = {"万": 0, "筒": 1, "条": 2}.get(my_q) if my_q in "万筒条" else None
        sh = eng.shanten_normal(c, melds_n, que_idx)
    except Exception:
        sh = 9
    bad_hand = sh >= 3

    # 3) 进章不佳
    poor_draw = False
    if strategy and strategy.get("ok"):
        eff = strategy.get("eff_alive_n", 0)
        nom = strategy.get("nominal_alive_n", 0)
        if nom and eff / float(nom) < 0.5:
            poor_draw = True

    # 4) 他家做大牌
    opp_big = 0
    if goals and goals.get("ok"):
        for s in ("left", "top", "right"):
            gd = (goals.get("seats") or {}).get(s) or {}
            mg = gd.get("main_goal") or {}
            if mg.get("big"):
                opp_big += 1

    score = 0
    features = []
    if passive_que:
        score += 2
        features.append("2V1V1缺门被动(自家两门三家要)")
    if bad_hand:
        score += 2
        features.append("手牌质量差(%d向听)" % sh)
    if poor_draw:
        score += 1
        features.append("进章不佳")
    if opp_big >= 1:
        score += 1
        features.append("%d家做大牌" % opp_big)

    # 逆风=缺门被动(必要条件) + 至少2分其它恶化信号
    adverse = bool(passive_que and score >= 4)
    level = "逆风" if adverse else ("偏逆" if score >= 3 else "正常")
    advice = ["目标少输不突围", "扣生章", "不乱碰动章", "烂牌划水"] if adverse else []

    return {"adverse": adverse, "score": score, "level": level,
            "features": features, "advice": advice,
            "passive_que": passive_que, "shanten": sh, "opp_big": opp_big,
            "why_short": ("逆风局：" + "、".join(features)) if adverse else "非逆风"}


def advance_gate(sh_before, sh_after):
    """前进原则：动作后向听必须真的下降(或至少不升)。课程：碰了不前进=违反快速原则。
    sh_after < sh_before → 前进；相等 → 原地(仅防守/特殊目的允许)；升 → 倒退。"""
    if sh_before is None or sh_after is None:
        return "未知"
    if sh_after < sh_before:
        return "前进"
    if sh_after == sh_before:
        return "原地"
    return "倒退"


if __name__ == "__main__":
    # 机遇牌：清一色万底子
    A = ["1万", "2万", "3万", "3万", "4万", "5万", "6万", "6万", "7万", "8万", "9万", "2条", "4条", "6条"]
    # 小牌：散、杂
    B = ["1万", "5万", "9万", "1筒", "5筒", "9筒", "1条", "5条", "9条", "2万", "8筒", "3条", "7条", "4万"]
    for nm, h, q in (("机遇牌例", A, "筒"), ("小牌例", B, "筒")):
        r = classify_hand(h, q)
        print(nm, "→", r["kind"], "分", r["score"], "|", r["why"])
    rec = {"melds": {"left": [], "top": [{"tile": "5万"}, {"tile": "9万"}], "right": []},
           "river": {"left": ["1条"] * 9, "top": ["1筒"] * 9, "right": ["1万"] * 9}}
    print("敌家强弱:", enemy_pressure(rec))
    print("前进:", advance_gate(3, 2), advance_gate(3, 3), advance_gate(3, 4))
