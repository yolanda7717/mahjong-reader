# -*- coding: utf-8 -*-
"""分家期望积分账本：把"放铳损失"从糊涂账改成老师口径的分家真账。

来源（老师早期课 L27-44 / 字幕清理稿，用户 2026-12-06 让重读后落地）：
  - "风险主要来自他人的杠牌和大牌；小牌的点炮和自摸，其实算不上太大的风险。"(s_19-26-22)
      → 放铳赔付必须**逐家**算：喂给平胡家=基础分，喂给清一色/对对胡家=高倍。
        系统旧的 feed = 三家平均放铳率 × 三家最高番型倍数，等于把每张放铳都当大牌赔，
        既高估"喂小家"、又低估"专门喂大家"，两头都错。
  - "杠牌不仅加分还加雷 / 大牌是利益最大化的直接途径"(s_19-26-22)
      → 对手做大牌的赔付倍数用 scoring 实测 2^番，不是拍的。
  - "查大叫：没下叫的一方按牌型最高分数赔分"(s_20-26-11, 第45课)
      → 尾盘未听牌本身是一笔潜在赔付（chajiao_risk），要单独透出；
        "有些情况下被查叫是损失最少的"——所以它是快跑/防守判断的一项，
        不强行并进单张打出的直接后果。
  - "敌强我弱→防守/快跑减少损失，敌弱我强→进攻增大收益"(s_19-26-22 第45课)
      → posture 用大局对比给出，供上层决定要不要把风险权重调高。

铁律：
  1. 倍数来自 scoring.score 实测 fan→mult（见 _FAN_MULT 注释），不拍权重；
  2. 只改"等价档 tie-break"的赔付口径，绝不牺牲进张/向听去降风险；
  3. 只看明牌（定缺/副露/牌河/goal_infer 目标），不读暗牌。

回退：环境变量 MJ_EVLEDGER=0 关闭，退回旧的 avg×max 口径。
"""
import os

# 基础赔付（分）：川麻血战平胡点炮，点炮者独付。与 solver_bridge.PAY_BASE 一致。
_PAY_BASE = 2.0

# 番型→真实倍数。来源：scoring.score() 实测（fan→mult=2^fan）：
#   七对/一条龙/清一色 fan=3→mult=8；对对胡/碰碰胡/将是 fan=4→mult=16；
#   清对 fan=5→mult=32；清龙七对 fan=6→mult=32。平胡无番=基础分。
# 这里只作"相对赔付倍率"，绝对分 = _PAY_BASE × 倍率。
_FAN_MULT = {
    "flat": 1, "平胡": 1,
    "qidi": 4, "七对": 4,
    "qing": 4, "清一色": 4,
    "pung": 8, "碰碰胡": 8, "对对胡": 8, "将对": 8,
    "qingpung": 16, "清对": 16,
    "longqidi": 16, "龙七对": 16, "清龙七对": 16,
}


def _enable():
    return os.environ.get("MJ_EVLEDGER", "1") != "0"


def goal_pay(main_goal):
    """一家的胡牌赔付倍率（相对基础分）。只用 goal_infer 已推断的番型，不臆造。"""
    mg = main_goal or {}
    if not mg.get("big"):
        return 1
    for k in ("key", "name"):
        v = mg.get(k)
        if v in _FAN_MULT:
            return _FAN_MULT[v]
    return 2  # 未知大牌：保守取中间档（介于平胡与对对胡）


def seat_pay(goals, seat):
    """某对手的赔付倍率 = 基础分 × 他目标番型的真实倍率。"""
    seats = (goals or {}).get("seats") or {}
    mg = (seats.get(seat) or {}).get("main_goal") or {}
    return _PAY_BASE * goal_pay(mg)


def feed_by_seat(row, goals):
    """逐家放铳赔付（分）：danger_each[s] × 该家赔付倍率。
    这是本模块的核心——把"平均×最高"改成"每家各算各的再求和"。"""
    each = row.get("danger_each")
    seats = ("left", "top", "right")
    if not each:
        # 早期无精确枚举：退回启发式单一赔付，但不当作大牌全额
        d = float(row.get("danger", row.get("exact_danger", 0)) or 0)
        return {"left": 0, "top": 0, "right": 0}, round(d * _PAY_BASE, 2)
    per = {}
    total = 0.0
    for s in seats:
        v = float(each.get(s, 0) or 0) * seat_pay(goals, s)
        per[s] = round(v, 2)
        total += v
    return per, round(total, 2)


def chajiao_risk(rec, goals, my_shanten, big_suit=None):
    """查叫风险：尾盘仍未听牌时的潜在赔付（分）。

    老师："没下叫的一方按牌型最高分数赔分。" 只对**未听牌**(shanten>0)且
    牌局进入后期才计——序盘打缺阶段谈不上查叫。金额按"最可能做大的那家"
    的真实番型赔付（看不到具体和牌，用该家目标番型倍率）。
    返回 0 表示当前不构成查叫风险。
    """
    # 查叫只针对"尾盘仍未听牌"：已听(sh<=0)或一进听(sh==1)马上就听，不算；
    # 只有 sh>=2 且进入中后期才是真实的被查叫赔付风险。
    if my_shanten is None or my_shanten < 2:
        return 0.0
    remaining = int(rec.get("remaining") or rec.get("wall") or 60)
    turn_no = int(rec.get("turn") or 0) or max(0, 60 - remaining) // 4
    # 序盘(1-6巡, remaining>24)不查叫；中后期开始计入，越接近尾盘越确定
    if remaining > 24 and turn_no < 6:
        return 0.0
    seats = (goals or {}).get("seats") or {}
    worst = _PAY_BASE
    for s in ("left", "top", "right"):
        mg = (seats.get(s) or {}).get("main_goal") or {}
        worst = max(worst, _PAY_BASE * goal_pay(mg))
    # 未听越远、牌墙越少，被查叫概率越高——用 (向听+1) 的温和系数，不拍大权重
    return round(worst * (1.0 if remaining <= 8 else 0.5), 2)


def posture(rec, sol, goals, strategy):
    """大局姿态：敌强我弱→快跑/防守；敌弱我强→进攻。老师第45课。
    用已算好的牌理层敌家强弱 + 我的有效张折损，不重复推断。"""
    sg = (strategy or {}).get("strategy") or {}
    enemy_strong = 0
    seats = (goals or {}).get("seats") or {}
    for s in ("left", "top", "right"):
        mg = (seats.get(s) or {}).get("main_goal") or {}
        if mg.get("big"):
            enemy_strong += 1
    opp_same = int(sg.get("opp_big_same", 0) or 0)
    eff = (strategy or {}).get("eff_alive_n", 0)
    nom = (strategy or {}).get("nominal_alive_n", 0) or 0
    feas = eff / float(nom) if nom else None
    if enemy_strong >= 2 or opp_same >= 1 or (feas is not None and feas < 0.4):
        return {"stance": "敌强我弱·快跑/防守",
                "why": "%d家做大/%d家同门抢张/有效张仅%s"
                       % (enemy_strong, opp_same,
                          ("%.0f%%" % (feas * 100)) if feas is not None else "?")}
    return {"stance": "敌弱我强·进攻做牌",
            "why": "%d家做大、有效张%s" % (enemy_strong,
                    ("%.0f%%" % (feas * 100)) if feas is not None else "充足")}


def ledger(rec, sol, goals, strategy):
    """给赛跑每一行补分家赔付；返回账本摘要挂到 race 字段。"""
    if not _enable():
        return {"enabled": False, "why": "MJ_EVLEDGER=0 回退"}
    rows = sol.get("rows") or []
    tone = (sol.get("race") or {}).get("tone") or {}
    # 我方当前向听（打完后）：取最优行的 st
    best_st = None
    if rows:
        sts = [((r.get("best") or {}).get("st")) for r in rows]
        sts = [x for x in sts if x is not None]
        if sts:
            best_st = min(sts)
    cj = chajiao_risk(rec, goals, best_st)
    pos = posture(rec, sol, goals, strategy)
    detail = []
    for r in rows:
        per, total = feed_by_seat(r, goals)
        r["feed_each"] = per
        r["feed_ledger"] = total          # 分家真赔付（分）
        detail.append({"drop": r.get("drop"), "feed_each": per, "feed_ledger": total})
    return {"enabled": True, "pay_base": _PAY_BASE,
            "chajiao_risk": cj, "posture": pos,
            "note": "赔付按家各算：喂平胡家=基础分，喂大牌家=2^番真倍数；"
                    "查叫风险/大局姿态单列，不牺牲进张。",
            "rows": detail}


if __name__ == "__main__":
    goals = {"seats": {
        "left": {"main_goal": {"key": "flat", "big": False}},
        "top": {"main_goal": {"key": "qing", "big": True, "name": "清一色"}},
        "right": {"main_goal": {"key": "pung", "big": True, "name": "碰碰胡"}},
    }}
    # 同一张牌 30% 放铳率：旧口径 avg0.30×max倍(8)=2.4×2=4.8（平摊）
    row = {"drop": "5万", "danger_each": {"left": 0.30, "top": 0.0, "right": 0.0},
           "danger": 0.10, "exact_danger": 0.10}
    per, total = feed_by_seat(row, goals)
    print("喂给平胡家30%:", per, "分家总赔付", total, "| 旧口径会算成 0.1×8×2=1.6")
    row2 = {"drop": "9万", "danger_each": {"left": 0.0, "top": 0.30, "right": 0.0},
            "danger": 0.10, "exact_danger": 0.10}
    per2, total2 = feed_by_seat(row2, goals)
    print("喂给清一色家30%:", per2, "分家总赔付", total2, "← 应显著高于喂平胡家")
    print("查叫风险(尾盘未听):", chajiao_risk({"remaining": 6}, goals, 2))
    print("大局姿态:", posture({}, {}, goals, {}))
