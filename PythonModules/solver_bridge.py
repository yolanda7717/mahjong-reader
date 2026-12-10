# -*- coding: utf-8 -*-
"""求解器桥接：把主链 rec 翻译成求解器输入，让"现场算"直接驱动主决策。

设计原则（用户三次点醒，2026-12-06 定稿）：
  牌是死的，AI 是灵活的。麻将就 27 种牌、每次 14 张，排列组合有限，
  不需要背规则——给定这一手 + 全部明牌，现场搜索每条打法的未来路线，
  算向听、算进张、算路线一致性，选最优。这就是"系统自己思考"。

信息边界（隐私红线，绝不越界）：
  求解器只用"明牌" = 自己手牌 + 四家牌河 + 四家副露 + 剩余牌墙。
  **绝不读对手手牌**。对手暗牌对系统不可见，也不该可见。

主链接入边界（守住血战到底铁律）：
  - 定缺未打完（手里还有缺门牌）→ 不接管，交规则层必打缺。
  - 听牌 / 胡 / 碰杠决策 → 不接管，那些是确定性事实，规则层算更准。
  - 只接管"普通弃牌该打哪张"这一个问题。
"""
import os
import sys

import importlib.util

_HERE = os.path.dirname(os.path.abspath(__file__))
_MJTEST = os.path.join(_HERE, "mjtest")
_BLOOD = os.path.join(_MJTEST, "ourbrain", "blood_mahjong")


def _load_solver():
    """隔离加载求解器：blood 版 shanten 顶部 `from tiles import counts_of...`，
    但主链 decision.py 已把根 tiles 注册进 sys.modules，同名遮蔽会让 shanten
    拿到根 tiles（无 counts_of）而崩。这里临时把 blood 版 tiles 顶上去，
    加载完 shanten/solve_hand 后恢复——shanten 已绑定函数引用，恢复不影响它。
    """
    _saved = sys.modules.get("tiles")
    _path_snapshot = list(sys.path)
    try:
        if _BLOOD not in sys.path:
            sys.path.insert(0, _BLOOD)
        spec = importlib.util.spec_from_file_location("tiles", os.path.join(_BLOOD, "tiles.py"))
        bm_tiles = importlib.util.module_from_spec(spec)
        sys.modules["tiles"] = bm_tiles
        spec.loader.exec_module(bm_tiles)
        # 现在加载 shanten（会 from tiles import 拿到 blood 版）
        import shanten
        if _MJTEST not in sys.path:
            sys.path.insert(0, _MJTEST)
        import solve_hand
        return solve_hand
    finally:
        # 恢复主链原本的 tiles 与 sys.path，避免污染其它模块
        if _saved is not None:
            sys.modules["tiles"] = _saved
        else:
            sys.modules.pop("tiles", None)
        sys.path[:] = _path_snapshot


_SOLVER = _load_solver()


def _my_melds(rec):
    return (rec.get("melds") or {}).get("self") or (rec.get("melds") or {}).get("center") or []


def _is_kong(kind):
    k = str(kind or "").lower()
    return "kong" in k or "gang" in k or "杠" in k


def _que_idx(rec):
    q = rec.get("que")
    if isinstance(q, dict):
        q = q.get("suit") or q.get("name")
    if q is None:
        return None
    return {"万": 0, "筒": 1, "条": 2}.get(str(q).strip()[0:1]) if str(q).strip() else None


def _has_que_tile(rec):
    """手里是否还有缺门牌（血战到底铁律：有缺必须先打缺）。"""
    qi = _que_idx(rec)
    if qi is None:
        return False
    for t in (rec.get("hand") or []):
        s = str(t).strip()
        for i, nm in enumerate(("万", "筒", "条")):
            if nm in s:
                if i == qi:
                    return True
                break
    return False


def _build_seen(rec, hand):
    """明牌集合（中文牌名列表，可重复）：自己手牌 + 四家牌河 + 四家副露。"""
    seen = list(hand)
    for _seat, river in (rec.get("river") or {}).items():
        for t in (river or []):
            s = str(t).strip()
            if s and s != "?":
                seen.append(s)
    for _seat, melds in (rec.get("melds") or {}).items():
        for m in (melds or []):
            try:
                if isinstance(m, dict):
                    tile_name = str(m.get("tile", ""))
                else:
                    idx = int(m[0])
                    tile_name = "%d%s" % (idx % 9 + 1, ("万", "筒", "条")[idx // 9])
                kind = m.get("kind") if isinstance(m, dict) else (m[1] if len(m) > 1 else "pong")
                n = 4 if _is_kong(kind) else 3
                seen.extend([tile_name] * n)
            except Exception:
                pass
    return seen


def _ti(name):
    """'9万' -> 8（主目录 tiles 编码，与 mjtest/engine 一致）。"""
    return {"万": 0, "筒": 9, "条": 18}[name[1]] + int(name[0]) - 1


def _opp_view(rec):
    """从 rec 组出引擎危险度要的对手视图（只用明牌：牌河/副露/缺门）。"""
    out = []
    for seat in ("left", "top", "right"):
        qb = rec.get("que_by_seat") or {}
        qraw = qb.get(seat) if isinstance(qb, dict) else None
        qi = {"万": 0, "筒": 1, "条": 2}.get(str(qraw)[0:1]) if qraw else None
        disc = [_ti(str(x)) for x in ((rec.get("river") or {}).get(seat) or [])
                if str(x).strip() and str(x).strip()[0:1] in "123456789"]
        melds = []
        for m in ((rec.get("melds") or {}).get(seat) or []):
            try:
                t = m.get("tile") if isinstance(m, dict) else None
                if t:
                    melds.append((_ti(str(t)), str(m.get("kind", "pong"))))
            except Exception:
                pass
        out.append({"que": qi, "discards": disc, "melds": melds,
                    "ting": False, "hu_already": bool((rec.get("hu") or {}).get(seat))})
    return out


def _attach_defense(rec, sol):
    """攻防联合：给求解器每行补上点炮风险与期望赔付（与主链同一套引擎，单位=分）。

    这是"卡死的位置"的破解：过去进攻（求解器）和防守（规则层）是两套逻辑、
    用 A/B 调和；现在把点炮赔付算成同一单位的分，和进攻收益并列展示——
    一个目标函数，现场算，不拍权重，不跑统计。
    """
    try:
        if _MJTEST not in sys.path:
            sys.path.insert(0, _MJTEST)
        import engine as _eng
        opps = _opp_view(rec)
        turn = max(0, int(rec.get("turn") or 0)) or max(0, 60 - int(rec.get("remaining") or 60)) // 4
        # 赔付基准：血战到底点炮，点炮者独付。平胡=2番→赔付2分(2^1)；
        # 对手若疑似大牌(副露≥2或碰邻雷区)，engine.tile_danger 已放大概率，
        # 这里用统一的2分基准把"点炮率"换算成"期望赔付(分)"，与进攻同单位。
        PAY_BASE = 2.0
        for row in sol.get("rows", []):
            t = _ti(row["drop"])
            d = _eng.tile_danger(t, opps, turn=turn)
            row["danger"] = round(d, 3)
            row["ev_loss"] = round(d * PAY_BASE, 3)   # 期望赔付（分）——与进攻同单位
        # 净选择：只在进攻完全等价（同向听、同进张）的行里，用赔付更低者决胜——
        # 绝不为了降风险牺牲进张（那会变成拍权重的老路）。
        best_st = min(r["best"]["st"] for r in sol["rows"])
        best_uk = max(r["best"]["ukeire"] for r in sol["rows"] if r["best"]["st"] == best_st)
        pool = [r for r in sol["rows"]
                if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk]
        safest = min(pool, key=lambda r: r.get("ev_loss", 0))
        sol["safest"] = safest["drop"]          # 进攻最优档里最安全的一张
        sol["defense_attached"] = True
    except Exception as e:
        print("[solver_bridge] 防守联合异常(进攻照常):", e)
        sol["defense_attached"] = False
    return sol


def _attach_tile_read(rec, sol):
    """读牌层（老师 L9 算牌核心原理）：读三家对手最近的非缺门弃牌，
    判定五种形式（孤章/顺子多章/对子多章/对子靠章/打防守），
    产出"对手正在等的牌"信号，供等价档决胜时避喂牌。

    老师原话："分析敌家打出来的牌，在他手上有没有靠章……
    通过分析这些形式，可以更好地推测对手的手牌情况，做出合理应对。"
    """
    if os.environ.get("MJ_TILE_READ") == "0":
        sol.setdefault("tile_read", {"attached": False, "off": True})
        return sol
    try:
        import tile_read as tr
        reads = {}
        waiting = []  # (seat, 等牌索引)
        for seat in ("left", "top", "right"):
            river = (rec.get("river") or {}).get(seat) or []
            q = (rec.get("que_by_seat") or {}).get(seat)
            que_idx = tr.SUITS.index(str(q)[0]) if q and str(q)[0] in tr.SUITS else None
            found = None
            for t in reversed(river):  # 从最近往前的非缺门牌
                try:
                    idx = tr.ti(t)
                except Exception:
                    continue
                if que_idx is not None and idx // 9 == que_idx:
                    continue
                found = t
                break
            if found is None:
                continue
            r = tr.read_discard(rec, seat, found)
            reads[seat] = r
            # 对子多章/对子靠章：他正在等这张弃牌的靠章（想进/已下叫）
            if not r.get("skip") and r["best"] in ("对子多章", "对子靠章"):
                y = r["idx"]
                s = y // 9
                lo = s * 9
                for d in (-2, -1, 1, 2):
                    j = y + d
                    if lo <= j < lo + 9:
                        waiting.append((seat, j))
        for row in sol.get("rows", []):
            t = _ti(row["drop"])
            row["read_danger"] = sum(1 for _, j in waiting if j == t)
        sol["tile_read"] = {"attached": True, "seats": reads,
                            "waiting_n": len(waiting)}
    except Exception as e:
        print("[solver_bridge] 读牌层异常(进攻照常):", e)
        sol.setdefault("tile_read", {"attached": False})
    return sol


def _attach_press(rec, sol):
    """向下压层（老师第25课后半）：扫三家对手非缺门弃牌，聚合"被压住的牌"。

    老师原话："在打完缺门之后，如果敌家打出的牌符合向下压原则，可以判断敌家
    的手牌情况——其向下压的一搭已经组搭完成，或者根本没有"（2压1、3压21、4压32、
    5中心不压、8压9、7压89、6压789）。

    落点：被压住的牌 p 对敌家已定型（搭子组完或根本没有），打 p 不喂他。
    给每行候选补 press_locked = 这张弃牌被几家向下压"压住"（越大越安全），
    供赛跑裁决在等价档内做 tie-break；同时透出三家明细供前端诊断。
    """
    if os.environ.get("MJ_PRESS") == "0":
        sol.setdefault("press", {"attached": False, "off": True})
        return sol
    try:
        import press_read as pr
        pl = pr.press_locked(rec)
        locked = pl["locked"]
        for row in sol.get("rows", []):
            t = _ti(row["drop"])
            row["press_locked"] = locked[t]
        sol["press"] = {
            "attached": True,
            "locked": {pr.tn(i): locked[i] for i in range(27) if locked[i]},
            "seats": {s: [{"tile": r["tile"], "zone": r.get("zone"),
                           "pressed": r.get("pressed_cn", []),
                           "structure": r.get("structure", [])}
                          for r in pl["seats"][s]]
                      for s in ("left", "top", "right")},
        }
    except Exception as e:
        print("[solver_bridge] 向下压层异常(进攻照常):", e)
        sol.setdefault("press", {"attached": False})
    return sol


def _attach_board_picture(rec, sol):
    """整场局面模型：把四家定缺/牌河/副露融合成一个整体，再反过来看每张候选。

    用户核心批评："定缺、手牌、牌河、副露从来没当成整体看过"。
    这里先建整体画像，再给每行候选标注它在整桌里的处境：
      本门几家要（流通快慢）、全场剩几张、对手在做什么门、听牌嫌疑。
    这就是"整体看完再来分析自己的牌"——一张牌的价值由整桌决定。
    """
    try:
        import board_model as _bm
        model = _bm.BoardModel(rec)
        pic = model.picture()
        alive = pic["alive"]
        demand = pic["demand"]
        for row in sol.get("rows", []):
            t = _ti(row["drop"])
            s = t // 9
            it_list = []
            for seat in ("left", "top", "right"):
                it = pic["intents"][seat]
                # 这家在做这张牌的门吗？
                making = it["main_suit"] == s
                it_list.append({"seat": seat, "making_my_suit": making,
                                "tenpai": it["tenpai_susp"],
                                "que": it["que"]})
            row["board"] = {
                "demand": demand[s],              # 本门几家要（少=流通快）
                "alive": alive[t],                # 这张全场还剩几张
                "danger_suits": [x["seat"] for x in it_list
                                 if x["making_my_suit"] and x["tenpai"] >= 0.3],
            }
        # 整场视野下的"该清哪门"：缺门优先已由铁律保证；此处给流通性最好的门的牌加分
        sol["board"] = {
            "demand": {_bm.SUITS[k]: v for k, v in demand.items()},
            "intents": {s: {"main_suit": (_bm.SUITS[pic["intents"][s]["main_suit"]]
                          if pic["intents"][s]["main_suit"] is not None else None),
                          "tenpai": pic["intents"][s]["tenpai_susp"]}
                        for s in ("left", "top", "right")},
            "n_alive": pic["n_alive"],
        }
        # 整场视野下的最终决胜：进攻完全等价的行里，
        # 优先打"本门要的人少(留着没用)+全场剩得多(打了不喂人)"的牌。
        best_st = min(r["best"]["st"] for r in sol["rows"])
        best_uk = max(r["best"]["ukeire"] for r in sol["rows"] if r["best"]["st"] == best_st)
        pool = [r for r in sol["rows"]
                if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk]
        main_suit = sol.get("main_suit")
        def whole_view_key(r):
            t = _ti(r["drop"])
            b = r.get("board", {})
            # ★ 用户 2026-12-08 定调：按打法自动认出的主门(清一色)必须保，
            #   等价档内绝不打主门。原先只看"要的人少=先打"，两家缺条时把
            #   主门条子当废牌打掉，方向反了。保主门置于所有流通性键之前。
            keep_main = 1 if (main_suit is not None and t // 9 != main_suit) else 0
            # ★ 等价档内「搭子形状」优先于流通性：老师五搭牌"保两面/坎张、
            #   拆边张断搭"是铁律。旧版这里用 read_danger/demand/alive 排序，
            #   把搭子层(_attach_partials)刚选好的形状最优牌又覆盖掉——三层
            #   各自为政、后层推翻前层，导致"该拆边张却保了边张"。
            #   形状分是打掉后剩余搭子质量(越高越该打)，置于流通键之前；
            #   读牌避喂作为形状相同时的次级键保留。
            shape_score = (r.get("shape") or {}).get("score")
            if os.environ.get("MJ_SHAPE_IN_RACE", "1") == "0":
                shape_score = None                 # 回退：形状不参与（旧口径）
            return (-keep_main,                    # 副门(非主门)优先打，主门留到最后
                    -(shape_score if shape_score is not None else -99),  # 形状最优优先
                    r.get("read_danger", 0),       # 读牌：没人正在等这张→先打（避喂牌）
                    b.get("demand", 4),            # 要的人越少越该先打（这门对我流通慢/没用）
                    b.get("alive", 0),             # 剩得越少越接近绝张、留着没用→先打
                    r.get("ev_loss", 0))           # 赔付低的优先
        sol["pick"] = min(pool, key=whole_view_key)["drop"]
        sol["board_attached"] = True
    except Exception as e:
        print("[solver_bridge] 整场画像异常(进攻照常):", e)
        sol["board_attached"] = False
    return sol


def _attach_wait_infer(rec, sol):
    """精确听牌推断：枚举对手所有可能和牌形，数出"打这张落在他 X% 的胡牌形里"。

    与启发式 danger 不同——这是从明牌约束（绝张剔除/缺门剔除/副露扣减）现场
    枚举出来的确定性证据。用户 2026-12-06："他要听牌就那几种组合，为什么算不出来"。
    给每行补:
      wait_pct   = 三家对手中"能听此牌"的最高概率(%)
      wait_pct_avg = 三家平均(%)
      is_genbutsu = 是否某家现物（现物对手绝不可能胡）
      exact_danger = 精确放铳率(0~1)，= wait_pct_avg/100 × 现物修正(有现物则大幅降低)
    """
    try:
        _HERE = os.path.dirname(os.path.abspath(__file__))
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        import wait_infer as wi
        inf = wi.infer_all(rec)
        exact_ok = any(inf["seats"][s].get("exact") for s in ("left", "top", "right"))
        rivers = rec.get("river") or {}
        for row in sol.get("rows", []):
            tile = row["drop"]
            idx = wi.ti(tile)
            pcts, gb = [], False
            for s in ("left", "top", "right"):
                seat_info = inf["seats"][s]
                hit = next((w for w in seat_info["waits"] if w["idx"] == idx), None)
                # 用读牌后可能性（含现物归零/舍牌衰减），不是纯和牌形覆盖度
                pcts.append((hit.get("read_pct", hit["pct"]) / 100.0) if hit else None)
                if hit and hit.get("genbutsu"):
                    gb = True
                if tile in (rivers.get(s) or []):
                    gb = True
            if not exact_ok:
                # 早期降级：不用精确值覆盖启发式，透出标记让前端知道来源
                row["wait_pct"] = None
                row["wait_pct_avg"] = None
                row["exact_danger"] = row.get("danger")  # 沿用启发式
                row["is_genbutsu"] = gb
                continue
            seats = ("left", "top", "right")
            pcts = [p if p is not None else 0.0 for p in pcts]
            # 【老师早期课：风险分家算】逐家放铳率留着——"打给对家小胡没事，
            # 打给下家清一色就完了"。平均会抹掉这个差别，积分账本要用逐家值。
            # 现物按家独立归零（某家现物只保那一家，不连坐另外两家）。
            each = {}
            for s, p in zip(seats, pcts):
                each[s] = 0.0 if tile in (rivers.get(s) or []) else p
            row["danger_each"] = {s: round(each[s], 3) for s in seats}
            avg = sum(each.values()) / 3.0
            row["wait_pct"] = round(max(pcts) * 100, 1)
            row["wait_pct_avg"] = round(avg * 100, 1)
            row["is_genbutsu"] = gb
            row["exact_danger"] = round(avg, 3)
        sol["wait_infer"] = {
            "attached": True,
            "danger_ranking": inf.get("danger_ranking", []),
            "exact": exact_ok,
            "seats": {s: {"que": inf["seats"][s]["que"],
                          "exact": inf["seats"][s].get("exact", False),
                          "reason": inf["seats"][s].get("reason"),
                          "shapes_n": inf["seats"][s]["shapes_n"],
                          "top_waits": inf["seats"][s]["top_waits"][:6],
                          "by_suit": inf["seats"][s].get("by_suit"),
                          "dead_n": inf["seats"][s]["dead_n"]}
                      for s in ("left", "top", "right")},
        }
        # 防御决胜升级：优先用精确放铳率（证据更硬），启发式作后备
        if sol.get("safest"):
            best_st = min(r["best"]["st"] for r in sol["rows"])
            best_uk = max(r["best"]["ukeire"] for r in sol["rows"] if r["best"]["st"] == best_st)
            pool = [r for r in sol["rows"]
                    if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk]
            safest = min(pool, key=lambda r: (r.get("exact_danger", r.get("ev_loss", 0)),
                                              r.get("ev_loss", 0)))
            sol["safest"] = safest["drop"]
    except Exception as e:
        print("[solver_bridge] 精确听牌推断异常(用回启发式):", e)
        sol.setdefault("wait_infer", {"attached": False})
    return sol


def _attach_qing_duel(rec, sol):
    """清一色对攻层（2026-12-08）：我和对家同门清一色时，精确避铳 + 防喂牌。

    用户核心场景："我和对家做清一色，对家收条我也收条……他需要什么、我不能
    打给他放铳、我需要的牌有没有被他拿死。" 枚举选择的同时把对手要的牌算进去。

    只产建议面板 sol["qing_duel"]，绝不改 sol["pick"]（防守力度由 race/ev_ledger
    在等价档内处理，这里不越权接管）。
    """
    if os.environ.get("MJ_QING_DUEL", "1") == "0":
        sol.setdefault("qing_duel", {"ok": False, "off": True})
        return sol
    try:
        import qing_duel as _qd
        duel = _qd.duel(rec, sol)
        if duel is not None:
            sol["qing_duel"] = duel
            sol["qing_duel_attached"] = True
        else:
            sol["qing_duel"] = {"ok": False, "why": "无同门清一色对攻场景"}
            sol["qing_duel_attached"] = False
    except Exception as e:
        print("[solver_bridge] 清一色对攻层异常(不影响主决策):", e)
        sol.setdefault("qing_duel", {"ok": False, "error": str(e)})
        sol["qing_duel_attached"] = False
    return sol


def _attach_general_defense(rec, sol):
    """一般大牌防守层（2026-12-08）：对手做清一色(大清)、我不做同门时，精确避铳+防喂牌。

    与 qing_duel 分工：qing_duel 管「我主门=对家清一色门」的对攻；本层管
    「对家清一色门 ≠ 我主门」的一般防守（我在做别的牌/平胡）。用户口径：
    平胡不躲、我缺门必打不躲、只有大清(3番起)才做必要防守。只产建议面板
    sol["general_defense"] 并写回精确 danger_each，落点由 _enforce_general_defense 收口。
    """
    if os.environ.get("MJ_GENERAL_DEFENSE", "1") == "0":
        sol.setdefault("general_defense", {"ok": False, "off": True})
        return sol
    try:
        import general_defense as _gd
        d = _gd.defend(rec, sol)
        if d is not None:
            sol["general_defense"] = d
            sol["general_defense_attached"] = True
        else:
            sol["general_defense"] = {"ok": False, "why": "无一般大牌威胁(非对攻)"}
            sol["general_defense_attached"] = False
    except Exception as e:
        print("[solver_bridge] 一般大牌防守层异常(不影响主决策):", e)
        sol.setdefault("general_defense", {"ok": False, "error": str(e)})
        sol["general_defense_attached"] = False
    return sol


def _enforce_general_defense(rec, sol):
    """一般大牌防守避铳落点（2026-12-08）：对手大清(3番起)、我当前 pick 正喂他
    清一色门 → 同向听档内换安全张（牺牲进张≤3，防守有度，不把牌效杀穿）。"""
    gd = sol.get("general_defense")
    if not isinstance(gd, dict) or not gd.get("ok"):
        return sol
    cur = sol.get("pick")
    if not cur:
        return sol
    rows = gd.get("rows") or []
    cur_row = next((r for r in rows if r.get("drop") == cur), None)
    if not cur_row or not cur_row.get("feed"):
        return sol
    cur_st = cur_row.get("st")
    if cur_st is None:
        return sol
    # 同向听档内找不喂牌的安全张
    safe = [r for r in rows if not r.get("feed") and r.get("st") == cur_st]
    if not safe:
        return sol
    best = max(safe, key=lambda r: (r.get("ukeire") or 0))
    cur_uk = cur_row.get("ukeire") or 0
    best_uk = best.get("ukeire") or 0
    # 护栏：牺牲进张超过 3 张就不换（防守有度，不为躲铳把牌效杀穿）
    if best_uk < cur_uk - 3:
        return sol
    feed_seats = cur_row.get("feed_seats") or []
    sol["pick"] = best["drop"]
    sol["general_defense"]["avoid_switch"] = {
        "from": cur, "to": best["drop"],
        "why": ("对手%s清一色(大清)·喂牌放铳%.0f%%·同向听换安全张(进张%d→%d)"
                % ("/".join(feed_seats), cur_row.get("danger", 0), cur_uk, best_uk)),
    }
    return sol


def _enforce_qing_duel(rec, sol):
    """清一色对攻避铳落点（2026-12-08）：对家做大清(门清/清对 3番起)时，
    我正打着他清一色门的牌（喂牌）→ 在同向听档内换成安全副门张。

    用户口径："对家平胡无所谓，清一色这样的大牌才做必要防守"。所以只在
    daqing（门清加番/清对方向）触发，素清不弃胡；只降少量进张不降向听，
    绝不为了躲铳把牌效杀穿——这是大牌防守的"必要"，不是无脑弃胡。
    """
    qd = sol.get("qing_duel")
    if not isinstance(qd, dict) or not qd.get("ok"):
        return sol
    # 只对"大清"（3番起）做代价型防守；素清(2番)按用户口径不弃胡
    if not any(d.get("fan_level") == "daqing" for d in qd.get("duelers", [])):
        return sol
    cur = sol.get("pick")
    if not cur:
        return sol
    rows = qd.get("rows") or []
    cur_row = next((r for r in rows if r.get("drop") == cur), None)
    if not cur_row or not cur_row.get("feed"):
        return sol
    cur_st = cur_row.get("st")
    if cur_st is None:
        return sol
    # 同向听档内找不喂牌的安全张
    safe = [r for r in rows if not r.get("feed") and r.get("st") == cur_st]
    if not safe:
        return sol
    # 选进张最多的安全张（牺牲尽量少）
    best = max(safe, key=lambda r: (r.get("ukeire") or 0))
    cur_uk = cur_row.get("ukeire") or 0
    best_uk = best.get("ukeire") or 0
    # 护栏：牺牲进张超过 3 张就不换（防守有度，不为躲铳把牌效杀穿）
    if best_uk < cur_uk - 3:
        return sol
    sol["pick"] = best["drop"]
    sol["qing_duel"]["avoid_switch"] = {
        "from": cur, "to": best["drop"],
        "why": ("对家%s门大清·喂牌放铳%.0f%%·同向听换安全张(进张%d→%d)"
                % (qd.get("my_suit_name"), cur_row.get("qing_danger", 0),
                   cur_uk, best_uk)),
    }
    return sol


def _attach_strategy(rec, sol):
    """策略自适应：把对手目标反哺到我的做牌。

    用户 2026-12-06 的闭环洞见："一家做碰碰胡，我们要胡的牌他家里拿了2个，
    就可以换听口；什么时候做大、什么时候快跑自然就出来了。"

    这里不改进攻主线（不牺牲进张去防守），只做两件事：
      1) 给每行补 effect 字段：名义进张 vs 扣除对手暗持后的有效进张
      2) 透出 strategy：做大/快跑的态势判断 + 变化中的换听口分析
    """
    try:
        import strategy_adapt as _sa
        import goal_infer as _gi
        goals = _gi.infer_all(rec, deep=False)
        sol["_goals"] = goals   # 复用给赛跑裁决，避免重复推断
        st = _sa.analyze(rec, goals)
        sol["strategy"] = st
        # 给每行补有效进张（若换听口分析里有对应弃牌）
        sw = {w["drop"]: w for w in st.get("switch_waits", [])}
        for row in sol.get("rows", []):
            w = sw.get(row["drop"])
            if w:
                row["eff_ukeire"] = w["eff_ukeire"]
                row["ukeire_lost"] = w["lost"]
                row["opp_take_note"] = w["note"]
                row["eff_good"] = w.get("good") or []   # 逐张有效进张（做大口径要按门数）
        # 换听口落地（极保守）：只在"进攻完全等价档"内，用有效进张决胜。
        # 即：名义向听/进张完全相同的几张牌里，若对手捏住了其中一张的进张，
        # 就改打另一张。绝不牺牲名义进攻去换听口——那是自杀式防守。
        switch_on = os.environ.get("MJ_STRATEGY_SWITCH", "1") != "0"
        if switch_on and st.get("ok") and st.get("switch_waits") and sol.get("rows"):
            best_st = min(r["best"]["st"] for r in sol["rows"])
            best_uk = max(r["best"]["ukeire"] for r in sol["rows"]
                          if r["best"]["st"] == best_st)
            eff_map = {w["drop"]: w["eff_ukeire"] for w in st["switch_waits"]}
            pool = [r for r in sol["rows"]
                    if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk
                    and r["drop"] in eff_map]
            if pool:
                cur = sol.get("pick")
                cur_eff = eff_map.get(cur)
                top = max(pool, key=lambda r: eff_map[r["drop"]])
                # 只有当最优档的有效进张明显领先当前 pick（≥1.5张差）才换
                if cur_eff is not None and eff_map[top["drop"]] - cur_eff >= 1.5 \
                        and top["drop"] != cur:
                    sol["strategy"]["switch_from"] = cur
                    sol["strategy"]["switch_to"] = top["drop"]
                    sol["strategy"]["switch_gain"] = round(eff_map[top["drop"]] - cur_eff, 1)
                    sol["pick"] = top["drop"]
        sol["strategy_attached"] = True
    except Exception as e:
        print("[solver_bridge] 策略自适应异常(不影响进攻):", e)
        sol.setdefault("strategy", {"ok": False, "error": str(e)})
        sol["strategy_attached"] = False
    return sol


def _attach_partials(rec, sol):
    """搭子层：老师五搭牌 + "拆搭保好搭"经验真正接进选牌（2026-12-06）。

    逐字稿 L27_44 第397-402行：
      "两面搭子的价值优于卡张搭子，卡张优于边张……遇到需要拆搭，
        就应该优先保留两面搭子，转而拆掉边章搭子"
    用户纠偏："所有前提都要结合牌局实时变化，不是死的规矩！
      比如搭子，有牌断了或者绝了那它可能就不是最好的了。"

    算法（现场算，不拍权重）：
      1) 对每张候选 drop，算出"打掉它之后"的搭子结构分 shape_quality
         —— 该分数已按 seen(四家牌河+副露+手牌)把断章/绝张搭子降级。
      2) 只在**进攻完全等价档**（同向听、同名义进张）内决胜：
         选"打后搭子结构最好"的那张（保住活两面、拆掉断搭/边张）。
      3) 绝不牺牲向听/进张——只做等价档 tie-break。开关 MJ_SHAPE 可回退。

    给每行补 row["shape"]={score,kinds,tiles[活张]}, sol["shape"] 汇总 + 改判轨迹。
    """
    if os.environ.get("MJ_SHAPE", "1") == "0":
        sol["shape"] = {"ok": False, "why": "MJ_SHAPE=0 已关闭"}
        return sol
    try:
        import partials as _p
        hand = [str(t).strip() for t in (rec.get("hand") or [])
                if str(t).strip() and str(t).strip() != "?"]
        counts0 = _p.counts_of(hand)
        seen_idx = [0] * 27
        for t in _build_seen(rec, hand):
            try:
                seen_idx[_p.ti(t)] += 1
            except Exception:
                pass
        qi = _que_idx(rec)
        melds_n = int(sol.get("melds_n") or 0)
        remaining = rec.get("remaining")
        # 老师牌例二(L1161-1187)：缺门要的人数(几家要)决定搭子价值——要的人越少越稀缺。
        demand = {0: 4, 1: 4, 2: 4}
        for seat, q in (rec.get("que_by_seat") or {}).items():
            if seat == "center":
                continue
            qs = {"万": 0, "筒": 1, "条": 2}.get(str(q).strip()[:1])
            if qs is not None:
                demand[qs] -= 1
        # 老师第31课六搭拆搭口诀：两对拆搭/三对拆对/四对看局势
        hint = _p.dismantle_hint(counts0, melds_n=melds_n, seen=seen_idx)
        dismantle_advice = hint["advice"] if hint else None
        for row in sol.get("rows", []):
            c = list(counts0)
            try:
                c[_p.ti(row["drop"])] -= 1
            except Exception:
                pass
            sq = _p.shape_quality(c, melds_n=melds_n, que=qi,
                                  seen=seen_idx, remaining=remaining,
                                  demand=demand, dismantle=dismantle_advice)
            row["shape"] = {"score": sq["score"], "kinds": sq["kinds"],
                            "tiles": sq["detail"].get("tiles", []),
                            "isolated": sq["detail"].get("isolated", 0),
                            "phase": sq["detail"].get("phase"),
                            "jue_iso": sq["detail"].get("jue_iso", []),
                            "one_away": sq["detail"].get("one_away"),
                            "one_away_bonus": sq["detail"].get("one_away_bonus", 0)}
        # 等价档决胜：同向听 + 同名义进张里，选打后搭子结构分最高的
        if sol.get("rows"):
            best_st = min(r["best"]["st"] for r in sol["rows"])
            best_uk = max(r["best"]["ukeire"] for r in sol["rows"]
                          if r["best"]["st"] == best_st)
            pool = [r for r in sol["rows"]
                    if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk]
            top = max(pool, key=lambda r: r.get("shape", {}).get("score", -99))
            cur = next((r for r in sol["rows"] if r["drop"] == sol.get("pick")), None)
            cur_score = cur.get("shape", {}).get("score", -99) if cur else -99
            top_score = top.get("shape", {}).get("score", -99)
            info = {"ok": True, "best_shape": top["drop"],
                    "best_score": top_score,
                    "rule": "等价档内保活搭、拆断章/边张(老师五搭牌)",
                    "pool": [{"drop": r["drop"], "shape": r.get("shape", {}).get("score")}
                             for r in pool]}
            # 等价档内（同向听+同名义进张）形状严格更优即换：
            # 进入 pool 的前提已经是进攻完全等价，形状分更高的就是严格更优
            # （保住活两面/坎张、拆掉边张断搭——老师五搭牌）。旧的 0.3 固定
            # 门槛会把"两面搭(0.62~0.88) vs 边张(0.35)"这种实质差异当成抖动
            # 吞掉（如 1条→留24坎张0.616 vs 打4条→留12边张0.352，差0.264
            # 被压，导致该拆边张却保了边张）。这里只留极小防抖下限，可用
            # MJ_SHAPE_MIN_GAIN 覆盖，默认 0.05（滤浮点噪声，不吞实质差异）。
            try:
                _min_gain = float(os.environ.get("MJ_SHAPE_MIN_GAIN", "0.05"))
            except Exception:
                _min_gain = 0.05
            if top["drop"] != sol.get("pick") and top_score - cur_score >= _min_gain:
                info["switch_from"] = sol.get("pick")
                info["switch_to"] = top["drop"]
                info["gain"] = round(top_score - cur_score, 2)
                info["min_gain"] = _min_gain
                sol["pick"] = top["drop"]
            sol["shape"] = info
        else:
            sol["shape"] = {"ok": False, "why": "无候选行"}
        sol["shape_attached"] = True
    except Exception as e:
        print("[solver_bridge] 搭子层异常(不影响进攻):", e)
        sol.setdefault("shape", {"ok": False, "error": str(e)})
        sol["shape_attached"] = False
    return sol


def _attach_race(rec, sol):
    """胡牌赛跑裁决：把"我多快胡/他多快胡/喂不喂他"收进一次估值。

    老师"有局求大、无局求快"的落点——先定调，再按定调切换"什么进张算好牌"，
    做大/快跑从估值里自然涌现，不再是贴在末尾的标签。
    只在推进等价档内用放铳赔付做 tie-break，绝不牺牲进张。
    """
    if os.environ.get("MJ_RACE", "1") == "0":
        sol["race"] = {"ok": False, "why": "MJ_RACE=0 已关闭"}
        return sol
    try:
        import race_eval as _re
        import goal_infer as _gi
        goals = sol.get("_goals") or _gi.infer_all(rec, deep=False)
        st = sol.get("strategy") or {}
        # 【老师课：看全局/推番型/推剩余→分家算赔付】先挂积分账本：
        # 逐家放铳率×该家真实番型倍数 + 查叫风险 + 敌我姿态，race 用它做等价档 tie-break。
        try:
            import ev_ledger as _el
            ledger = _el.ledger(rec, sol, goals, st)
        except Exception as _e:
            ledger = {"enabled": False, "error": str(_e)}
            print("[solver_bridge] 积分账本异常(退回旧赔付口径):", _e)
        result = _re.race(rec, sol, goals, st)
        result["ledger"] = ledger
        sol["race"] = result
        if result.get("ok") and result.get("pick"):
            # 裁决只在推进等价档内换牌：race 的 key 已保证同向听同名义进张才比口径分，
            # 这里再守一道——绝不降向听、绝不降名义进张。
            new = next((r for r in sol["rows"] if r["drop"] == result["pick"]), None)
            cur = next((r for r in sol["rows"] if r["drop"] == sol.get("pick")), None)
            if new and cur:
                new_st = new["best"]["st"]; cur_st = cur["best"]["st"]
                # 保刻子口径：用折扣进张(uke_pung)比较，避免把 solve 层已保刻子的选择
                # 因"名义进张低1-2张"误判成降推进而 veto 回拆刻子。
                _kp_on = os.environ.get("MJ_KEEP_PUNG", "1") != "0"
                new_uk = new.get("uke_pung", new["best"]["ukeire"]) if _kp_on else new["best"]["ukeire"]
                cur_uk = cur.get("uke_pung", cur["best"]["ukeire"]) if _kp_on else cur["best"]["ukeire"]
                if new_st <= cur_st and new_uk >= cur_uk:
                    sol["race"]["switch_from"] = cur["drop"]
                    sol["pick"] = result["pick"]
                else:
                    sol["race"]["veto"] = "推进不占优，保留原pick(不牺牲进张)"
                    sol["race"]["pick"] = cur["drop"]
        sol["race_attached"] = True
    except Exception as e:
        print("[solver_bridge] 赛跑裁决异常(不影响原决策):", e)
        sol.setdefault("race", {"ok": False, "error": str(e)})
        sol["race_attached"] = False
    return sol


def _enforce_main_suit(rec, sol):
    """最后一道收口：按用户打法自动认出的主门（清一色路线）必须保。

    用户 2026-12-08 定调：
      - 做什么牌用户自己决定，系统只从手牌结构"认"出已在走的路线（读，不是替他定）。
      - 认出主门后，等价档内（同向听、同进张——绝不牺牲推进）优先打副门散张、保主门。
    前面 board/partials/strategy/race 各层会在等价档内各自重排 pick，这里统一收口，
    保证任何一层都不能把主门牌打回来。带完整审计字段，可解释、可回退（MJ_MAIN_SUIT=0）。
    """
    info = {"ok": False}
    sol["main_suit_guard"] = info
    if os.environ.get("MJ_MAIN_SUIT", "1") == "0":
        info["why"] = "MJ_MAIN_SUIT=0 已关闭"
        return sol
    main_suit = sol.get("main_suit")
    rows = sol.get("rows") or []
    if main_suit is None or not rows:
        info["why"] = "未认出主门（牌型不偏，保持原决策）"
        return sol
    cur = next((r for r in rows if r["drop"] == sol.get("pick")), None)
    if not cur:
        info["why"] = "当前pick不在候选行"
        return sol
    if _ti(cur["drop"]) // 9 == main_suit:
        # 当前打的是主门牌 → 在等价档内找一张副门牌替换
        best_st = min(r["best"]["st"] for r in rows)
        best_uk = max(r["best"]["ukeire"] for r in rows if r["best"]["st"] == best_st)
        pool = [r for r in rows
                if r["best"]["st"] == best_st and r["best"]["ukeire"] == best_uk]
        alt = next((r for r in pool if _ti(r["drop"]) // 9 != main_suit), None)
        if alt:
            info.update(ok=True, main_suit=("万", "筒", "条")[main_suit],
                        switch_from=cur["drop"], switch_to=alt["drop"],
                        rule="等价档内保主门(清一色)，打副门散张；同向听同进张不牺牲推进")
            sol["pick"] = alt["drop"]
        else:
            info["why"] = "等价档内没有副门牌可换，保留原pick"
    else:
        info["why"] = "当前pick已是副门，无需收口"
    info["final_pick"] = sol.get("pick")
    return sol


def solve_from_rec(rec):
    """主链接口：返回求解器结果 dict（含 pick/rows/推演），失败返回 None（不接管）。"""
    try:
        hand = [str(t).strip() for t in (rec.get("hand") or []) if str(t).strip() and str(t).strip() != "?"]
        if not hand:
            return None
        # 铁律：手里还有缺门牌 → 不接管（必须先打缺）
        if _has_que_tile(rec):
            return None
        my_melds = _my_melds(rec)
        melds_n = len(my_melds)
        # 是否预判碰对子：只有"已经碰过"（用户在做碰碰胡）才预判；杠不算。
        # 用户分工(2026-12-09)：碰不碰/做什么牌归用户，系统只报即时最快听牌。
        has_pong = False
        # 副露牌名按张数展开（碰=3张/杠=4张），供主门识别统计该门真实张数
        melds_cn = []
        for m in my_melds:
            if not isinstance(m, dict):
                continue
            t = m.get("tile")
            if not t:
                continue
            kind = str(m.get("kind") or "pong").lower()
            if "pong" in kind or "peng" in kind or "碰" in kind:
                has_pong = True
            n = 4 if ("kong" in kind or "gang" in kind or "杠" in kind) else 3
            melds_cn.extend([t] * n)
        seen = _build_seen(rec, hand)
        sol = _SOLVER.solve(hand, melds_n, seen, que_idx=_que_idx(rec),
                            my_melds_cn=melds_cn, assume_peng=has_pong)
        sol["melds_n"] = melds_n
        sol["seen_n"] = len(seen)
        sol = _attach_defense(rec, sol)
        sol = _attach_tile_read(rec, sol)     # 读牌层：五种形式→对手正在等的牌
        sol = _attach_press(rec, sol)         # 向下压层：被压住的牌=敌家已定型、打它不喂
        sol = _attach_wait_infer(rec, sol)
        sol = _attach_partials(rec, sol)      # 搭子层：等价档内保活搭/拆断章(老师五搭牌)
        sol = _attach_board_picture(rec, sol)
        sol = _attach_strategy(rec, sol)
        sol = _attach_qing_duel(rec, sol)     # 清一色对攻：精确避铳+防喂牌（strategy后，可覆盖goals赔付）
        sol = _attach_general_defense(rec, sol)  # 一般大牌防守：精确避铳+防喂牌（非对攻）
        sol = _attach_race(rec, sol)          # 统一赛跑裁决（最后，收口所有信号）
        sol = _enforce_main_suit(rec, sol)    # 保主门（等价档内）
        sol = _enforce_qing_duel(rec, sol)    # 清一色对攻避铳落点（同向听档内换安全张）
        sol = _enforce_general_defense(rec, sol)  # 一般大牌防守避铳落点（同向听档内换安全张）
        sol.pop("_goals", None)              # 内部字段不外泄
        # ★ 已听牌保护（用户2026-12-09定调，最终收口）：
        #   用户分工=碰/杠/做什么牌自己定，系统只报最快听牌。
        #   只要"平胡口径"打完能听牌，就不许任何做大层(清一色/碰碰胡)拆听。
        #   放在所有 attach/enforce 之后——否则会被 _attach_partials/strategy 等覆盖。
        #   MJ_TING_LOCK=0 可一键回退。
        try:
            if os.environ.get("MJ_TING_LOCK", "1") != "0":
                _sh = _SOLVER._sh
                _ti = _SOLVER.ti
                hand_idx = [_ti(t) for t in hand]
                seen_idx = [0] * 27
                for t in seen:
                    seen_idx[_ti(t)] += 1
                ting = []
                for t in dict.fromkeys(hand):
                    _l = list(hand_idx)
                    _l.remove(_ti(t))
                    if _sh.shanten(_SOLVER._cnt(_l), melds_n, qing_suit=None) == 0:
                        uk = _sh.ukeire(_SOLVER._cnt(_l), melds_n,
                                        seen=seen_idx, qing_suit=None)[1]
                        ting.append((uk, -(_ti(t) % 9), t))
                if ting and sol.get("pick") not in [x[2] for x in ting]:
                    ting.sort(reverse=True)   # 进张多优先，牌值大 tie-break
                    sol["pick"] = ting[0][2]
                    sol["ting_locked"] = True
                else:
                    sol["ting_locked"] = False
        except Exception:
            pass
        return sol
    except Exception as e:
        print("[solver_bridge] 异常:", e)
        return None


if __name__ == "__main__":
    rec = {
        "hand": ["9万", "9万", "8万", "5万", "2筒", "7筒", "7筒", "3万"],
        "melds": {"self": [{"tile": "7万", "kind": "pong"}]},
        "que": "条",
        "river": {},
    }
    r = solve_from_rec(rec)
    print("桥接接管:", r and r["pick"])
