# -*- coding: utf-8 -*-
"""胡牌赛跑：把"我多快胡 / 他多快胡 / 这张喂不喂他"收进一次裁决。

来源（用户 2026-12-06 让重读老师课程后的开悟点）：
  - 老师总纲："根据出张、现张，结合手牌，判断别人的手牌，从而做最大概率的选择。"
  - "有局求大，无局求快。"  —— 关键洞察：这是**先定调，再按定调重新定义好牌**，
    不是算完再贴标签。
  - "关键张出来别急，多一份思考。" —— 放铳要用精确和牌形证据，不用模糊启发式。

为什么需要这一层（系统"还不够聪明"的根）：
  求解器算"我多快听"(st/ukeire)，wait_infer 算"这张喂不喂他"(exact_danger)，
  goal_infer/strategy_adapt 算"他在做大还是做平 + 他捏走了我哪些进张"。
  三者此前是**并列给看的报表**，最后"打哪张"靠四层等价档拼缝。
  本模块把它们收进**一个估值口径**：先定调（有局/无局），口径决定"进张算不算数"，
  再用真实赔付倍率把放铳并入同一比较——做大/快跑从估值里**自然涌现**。

铁律（继承用户一贯口径，绝不违反）：
  1. 只用真实量，不拍权重：
     - 进张 = 求解器/向听引擎现场搜索的张数；
     - 放铳 = 精确和牌形枚举概率(exact_danger) × 规则赔付倍数(2^番, 见 scoring.py)；
     - 定调 = 已算好的做大/求快分 + 有效张折损 + 对手抢张数。
  2. 不牺牲进张去防守：放铳只在"推进等价档"内做 tie-break，绝不降向听/降进张。
  3. 只接管求解器已经在跑的普通弃牌局面，不新增路线、不碰铁律分支。

回退：环境变量 MJ_RACE=0 关闭，系统退回原来的四层拼缝决策。
"""
import os

_BEI = {
    "flat": 1,        # 平胡 0番 ×1
    "qing": 4,        # 清一色 2番 ×4
    "pung": 4,        # 碰碰胡 2番 ×4
    "qidi": 4,        # 七对 2番 ×4
}
_BIG_NAME_BEI = {"清一色": 4, "碰碰胡": 4, "七对": 4, "对对胡": 4}


def _pay_mult(goals):
    """对手放铳赔付倍数（规则真值 2^番）。取三家里做大盘子的最高倍数。
    只把 main_goal 的番型映射到倍数，不臆造番型。"""
    mult = 1
    seats = (goals or {}).get("seats") or {}
    for s in ("left", "top", "right"):
        gd = seats.get(s) or {}
        mg = gd.get("main_goal") or {}
        if not mg.get("big"):
            continue
        k = mg.get("key")
        b = _BEI.get(k)
        if b is None:
            b = _BIG_NAME_BEI.get(mg.get("name"), 2)
        mult = max(mult, b)
    return mult


def set_tone(rec, sol, goals, strategy):
    """先定调：这把牌"有局求大"还是"无局求快"。

    全部用已算好的真实量，不拍：
      - big_score/flat_score：strategy_adapt 用有效张算的做大 vs 求快收益
      - feasibility = 有效余牌/名义余牌：对手捏走我的进张后我还剩多少
      - opp_big_same：几家同门做大抢我的张
    定调决定下一层"哪种进张算好进张"——这就是老师思路的落点。
    """
    sg = (strategy or {}).get("strategy") or {}
    if not (strategy or {}).get("ok"):
        return {"tone": "无局求快", "why": "策略层不可用，保守求快", "feasibility": None}
    big = sg.get("big_score", 0)
    flat = sg.get("flat_score", 0)
    opp_big_same = sg.get("opp_big_same", 0)
    eff_n = (strategy or {}).get("eff_alive_n", 0)
    nom_n = (strategy or {}).get("nominal_alive_n", 0) or 0
    feas = round(eff_n / float(nom_n), 2) if nom_n else None

    # 【老师早期课 2026-11-20/21】牌型先分三类(小牌/可塑牌/机遇牌)：
    #   "90%以上牌局无局求快，只有10%有局求大"；"机遇牌起手就好、天生做大胡，
    #    失误才对胜负影响大；小牌可塑牌失误不要紧"。
    # 所以做大不再只看 big>flat，还要过"机遇牌"这道先决门槛——求快是底座。
    hand_class = None
    enemy = None
    adverse = None
    if os.environ.get("MJ_TILELOGIC", "1") != "0":
        try:
            import tile_logic as _tl
            hand_class = _tl.classify_hand(
                rec.get("hand"), rec.get("que"),
                sol.get("melds_n", 0) if sol else 0,
                (rec.get("remaining") or rec.get("wall") or 60))
            enemy = _tl.enemy_pressure(rec, goals)
            adverse = _tl.adverse_situation(rec, goals, strategy)
        except Exception as e:
            hand_class = None  # 牌理层异常不影响原定调

    opportunity = bool(hand_class and hand_class.get("opportunity"))
    if big > flat and opp_big_same == 0 and (feas is None or feas >= 0.5):
        if hand_class and not opportunity:
            # 收益够但不是机遇牌 → 老师口径：求快才是底座，别为一点收益冒险做大
            tone = "无局求快"
            why = ("做大收益(%d)虽超求快(%d)，但牌型是【%s】不是机遇牌"
                   "（%s）；老师课：90%%牌局求快，机遇牌才值得冒险 → 按求快口径"
                   % (big, flat, hand_class["kind"], hand_class["why"]))
        else:
            tone = "有局求大"
            why = ("主门做大收益(%d)>求快(%d)、无人同门抢张、有效张留存%s"
                   % (big, flat, ("%.0f%%" % (feas * 100)) if feas is not None else "充足"))
            if hand_class:
                why += "、牌型为机遇牌(%s)" % hand_class["kind"]
            why += " → 按做大口径算好牌"
    else:
        tone = "无局求快"
        bits = []
        if opp_big_same:
            bits.append("%d家同门抢张" % opp_big_same)
        if big <= flat:
            bits.append("做大收益(%d)未超过求快(%d)" % (big, flat))
        if feas is not None and feas < 0.5:
            bits.append("有效张只剩%.0f%%" % (feas * 100))
        if hand_class and hand_class["kind"] == "小牌":
            bits.append("牌型小牌(求快底座)")
        if enemy and enemy.get("must_defend"):
            bits.append("对手做强(%s)需防守" % enemy["why"])
        why = "；".join(bits) + " → 按求快口径算好牌，避大牌赔付"

    # 逆风局（老师 L27_44 3444-3612）：2V1V1缺门被动+手牌差/进章难+他家做大 →
    # 目标少输不突围，强制求快防守，绝不冒险做大（比"有局求大"更硬的否决）。
    if adverse and adverse.get("adverse"):
        tone = "无局求快"
        why = ("%s；逆风局(%s)→少输防守、扣生章、不乱碰、烂牌划水"
               % (why, "、".join(adverse["features"])))

    return {"tone": tone, "why": why, "feasibility": feas,
            "big_score": big, "flat_score": flat, "opp_big_same": opp_big_same,
            "hand_class": hand_class, "enemy": enemy, "adverse": adverse}


def _suit_of(name):
    """'1万' / '万' / 0-26 索引 → 门号 0/1/2，无法识别返回 -1。"""
    s = str(name).strip()
    if not s:
        return -1
    # 数字开头的牌名：'1万' → 取最后一个字
    if s[0] in "123456789":
        return {"万": 0, "筒": 1, "条": 2}.get(s[-1:], -1)
    # 门名本身：'万'
    return {"万": 0, "筒": 1, "条": 2}.get(s[0], -1)


def race(rec, sol, goals, strategy):
    """统一裁决：先定调，再按口径给每行打分，一次选出该打的牌。

    返回 dict（挂到 solver 的 race 字段）：
      ok, tone{...}, pay_mult, rows[{drop, st, ukeire, eff_ukeire, big_in,
                                    exact_danger, feed_cost, coh, why}],
      pick, pick_reason, top_ranking
    """
    if not sol or not sol.get("rows"):
        return {"ok": False, "why": "无求解器行"}
    tone = set_tone(rec, sol, goals, strategy)
    pay = _pay_mult(goals)
    big_suit = _suit_of(((strategy or {}).get("strategy") or {}).get("big_suit") or "")
    if big_suit < 0:
        # big_suit 缺失时，按手牌众数门兜底（非缺门）——保证口径始终有主门
        hand = [str(t) for t in (rec.get("hand") or [])]
        cnt = [0, 0, 0]
        for t in hand:
            s = _suit_of(t)
            if s >= 0:
                cnt[s] += 1
        if any(cnt):
            big_suit = cnt.index(max(cnt))

    out_rows = []
    for r in sol["rows"]:
        b = r.get("best") or {}
        st = b.get("st", 9)
        uk = b.get("ukeire", 0)
        eff = r.get("eff_ukeire", uk)
        good = r.get("eff_good") or []
        # 做大口径：有效进张里落在我主门的数量（真实逐张统计，不拍）
        big_in = sum(1 for g in good if _suit_of(g) == big_suit) if big_suit >= 0 else 0
        dang = r.get("exact_danger")
        if dang is None:
            dang = r.get("danger", 0)
        feed = round(float(dang) * pay, 2)   # 旧口径：平均放铳率 × 最高倍数（糊涂账）
        # 【老师课：风险分家算】若积分账本已挂分家赔付，用真赔付做 tie-break：
        #   喂平胡家只赔基础分，喂清一色家赔 2^番 真倍数——同样放铳率，赔付差数倍。
        ledger_feed = r.get("feed_ledger")
        feed_tie = round(float(ledger_feed), 2) if ledger_feed is not None else feed
        out_rows.append({
            "drop": r["drop"], "st": st, "ukeire": uk, "eff_ukeire": eff,
            "big_in": big_in, "exact_danger": round(float(dang), 3),
            "feed_cost": feed, "feed_ledger": feed_tie,
            "feed_each": r.get("feed_each"),
            "read_danger": r.get("read_danger", 0),
            "press_locked": r.get("press_locked", 0),
            "coh": r.get("consistency", 0),
            # 搭子形状分（打掉后剩余搭子质量）——等价档内保两面/坎张、拆边张
            "shape_score": (r.get("shape") or {}).get("score"),
            # 保刻子信号（用户2026-12-09）：拆刻子按折扣进张算，等价档内保住更多刻子。
            # 用 solve 层算好的 uke_pung/keep_pung/break_pung，不在 race 重算。
            "uke_pung": r.get("uke_pung", uk),
            "keep_pung": r.get("keep_pung", 0),
            "break_pung": r.get("break_pung", 0),
        })

    # 估值口径：先推进（向听→进张），推进等价时用口径分，再等价时用赔付低者。
    # 有局：口径分=big_in（通向做大主门的进张才算好牌）
    # 无局：口径分=eff_ukeire（一切进张都算，越快听越好）
    # 形状分取值：无 shape 字段(关闭/异常)时给 -99，等价于旧的"形状不参与"。
    # 等价档内优先保住活搭——这是老师五搭牌铁律，先于危险/赔付账。危险度只在
    # 形状也相同时才介入（不再是"0.4 疑似就压掉听牌路线"）。
    # MJ_SHAPE_IN_RACE=0 可一键回退到旧口径（危险账优先）。
    _shape_first = os.environ.get("MJ_SHAPE_IN_RACE", "1") != "0"
    def _shape(x):
        if not _shape_first:
            return -99.0
        v = x.get("shape_score")
        return v if v is not None else -99.0

    # 保刻子（用户2026-12-09）：拆刻子按折扣进张(uke_pung)参与排序，
    # 等价档内优先保住更多刻子；只在向听相同档生效，听牌永远排最前。
    # MJ_KEEP_PUNG=0 回退到旧口径。
    _kp_on = os.environ.get("MJ_KEEP_PUNG", "1") != "0"
    def _uke(x):
        return x.get("uke_pung", x["ukeire"]) if _kp_on else x["ukeire"]
    def _keep(x):
        return (x.get("keep_pung", 0), -x.get("break_pung", 0)) if _kp_on else (0, 0)

    if tone["tone"] == "有局求大":
        def key(x):
            return (-x["st"], _uke(x)) + _keep(x) + (x["big_in"],
                    x["eff_ukeire"], _shape(x),
                    -x["feed_ledger"], -x["read_danger"],
                    x["coh"], x["press_locked"])
        metric = "big_in（做大主门进张）"
    else:
        def key(x):
            return (-x["st"], _uke(x)) + _keep(x) + (x["eff_ukeire"],
                    _shape(x),                     # 等价档内保两面/坎张、拆边张
                    -x["feed_ledger"], -x["read_danger"], x["coh"],
                    x["press_locked"])
        metric = "eff_ukeire（求快进张）"

    ranked = sorted(out_rows, key=key, reverse=True)
    pick = ranked[0]["drop"] if ranked else None
    top = ranked[0] if ranked else {}
    tied = [x["drop"] for x in ranked if key(x) == key(top)] if top else []

    why = ("定调【%s】：%s。按【%s】选——打%s 向听%d、进张%d"
           "（有效%d / 做大门%d）、放铳%.0f%%×赔付×%d=%.2f分。"
           % (tone["tone"], tone["why"], metric, top.get("drop"),
              top.get("st"), top.get("ukeire"), top.get("eff_ukeire"),
              top.get("big_in", 0), (top.get("exact_danger") or 0) * 100,
              pay, top.get("feed_cost", 0)))

    return {"ok": True, "tone": tone, "pay_mult": pay, "metric": metric,
            "rows": out_rows, "pick": pick, "pick_reason": why, "tied": tied}


if __name__ == "__main__":
    # 自测：两副牌，一副有局（主门厚、无人抢），一副无局（同门抢张）
    goals = {"seats": {
        "left": {"main_goal": {"key": "flat", "big": False}},
        "top": {"main_goal": {"key": "flat", "big": False}},
        "right": {"main_goal": {"key": "pung", "big": True, "name": "碰碰胡"}},
    }}
    good_case = {"ok": True, "strategy": {"big_score": 30, "flat_score": 12,
                 "opp_big_same": 0}, "eff_alive_n": 20, "nominal_alive_n": 24}
    bad_case = {"ok": True, "strategy": {"big_score": 10, "flat_score": 18,
                "opp_big_same": 2}, "eff_alive_n": 8, "nominal_alive_n": 24}
    for name, st in (("有局", good_case), ("无局", bad_case)):
        t = set_tone({}, {}, goals, st)
        print(name, "→", t["tone"], "|", t["why"])
