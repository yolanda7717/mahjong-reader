# -*- coding: utf-8 -*-
"""
引擎适配层：把识别结果 rec 喂给 blood_mahjong 最新策略，拿"打什么"。
=====================================================================

背景：
  - 识别侧与引擎侧各有一个 tiles.py，直接同时 import 会遮蔽（引擎要 rank_of，
    识别侧的 tiles 没有）。这里用"加载窗口"把引擎全套模块一次性载入：
    临时把 sys.modules['tiles'] 换成引擎版，加载完立即恢复识别侧 tiles。
    引擎各模块在加载时已把 suit_of/rank_of 等函数引用绑定进自己命名空间，
    之后恢复不影响它们。
  - 引擎 choose_discard(p, game) 依赖完整 game 对象，但真实截图只有：
    自己手牌 + 四家牌河 + 四家副露 + 缺门 + 剩余张数。构造一个"可见信息替身"：
      · 自己：hand/que/melds 填真值
      · 对手：melds/won 填真值，hand 留空（= 引擎视角"未见"，符合真实信息边界）
      · game.discards = 四家牌河合并；wall 长度由 remaining 反推
      · que_situation = {}（demand 缺省空，引擎按"无人明显要某门"处理）

只替换"打什么"这一手的核心决策；碰/杠/听口等需要"这张谁打的/点炮"等
截图拿不到的信息，仍由 decision.py 的规则层补全，避免硬接失真。
"""
import os
import sys
import json
import importlib.util

_BM_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "blood_mahjong"))

_mod = {}   # 引擎模块缓存

# §读牌校准：把 elimination_read 的相对分转成"整组读牌命中真胡张"的校准概率。
# 只用于面板展示（让分数可当概率读），不参与任何出牌/风险排序。
_READ_CALIB = None
def _read_calib_anchor():
    global _READ_CALIB
    if _READ_CALIB is None:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "data", "read_calib_anchor.json")
        try:
            with open(p, encoding="utf-8") as f:
                _READ_CALIB = json.load(f)
        except Exception:
            _READ_CALIB = {}
    return _READ_CALIB


def _read_calib_prob(raw, calib=None):
    """线性插值锚点；无表/异常返回 None（面板按"无校准数据"处理）。"""
    calib = calib if calib is not None else _read_calib_anchor()
    anchors = calib.get("anchors") or []
    if not anchors:
        return None
    try:
        raw = float(raw)
    except Exception:
        return None
    if raw <= anchors[0][0]:
        return anchors[0][1]
    for (x0, p0), (x1, p1) in zip(anchors, anchors[1:]):
        if raw <= x1:
            return p0 if x1 == x0 else p0 + (p1 - p0) * (raw - x0) / (x1 - x0)
    return anchors[-1][1]

def _SP(**kw):
    """决策链统一用「缺牌照杠」档（用户 2026-11-28：能杠就杠，杠分白拿）。

    差一档就少收一次杠钱；杠完补一张再打缺，规则上完全合法。
    自博弈基线里 policy 自己 new 的 SimplePolicy 不受影响（默认仍先打缺后杠），
    A/B 历史数字依旧可比。引擎版本旧、不认这个参数时自动退回默认档。
    """
    kw.setdefault("gang_before_que", True)
    try:
        return _mod["policy"].SimplePolicy(**kw)
    except TypeError:
        kw.pop("gang_before_que", None)
        return _mod["policy"].SimplePolicy(**kw)

# §49.38 局内路线状态开关（默认开，与 decision._GAME_PLAN 同口径）：
# rec.game_plan 存在时恢复引擎路线，跳过每手重算 plan_after_que。
_GAME_PLAN = os.environ.get("MJ_GAME_PLAN", "1") != "0"

# 异门副露否决清一色（默认开；A/B: 103手仅5手受影响、选牌零变化）：
# 已摊明的副露锁死一门，存在与目标门不同的副露时清一色物理上做不成。
# 打开时把误判的 route=big 降级为 dragon(有一条龙骨架)/normal(回归牌效)。
# 设 MJ_FOREIGN_MELD_NO_QING=0 可恢复引擎原行为（排障用）。
_FOREIGN_MELD_NO_QING = os.environ.get("MJ_FOREIGN_MELD_NO_QING", "1") != "0"


def _load_engine():
    """加载窗口：把引擎侧 tiles 临时顶替 sys.modules['tiles']，载入全套后恢复。"""
    if _mod.get("ok"):
        return
    saved = sys.modules.get("tiles")
    bm_in_path = _BM_DIR in sys.path
    if not bm_in_path:
        sys.path.insert(0, _BM_DIR)
    try:
        spec = importlib.util.spec_from_file_location("tiles", os.path.join(_BM_DIR, "tiles.py"))
        bm_tiles = importlib.util.module_from_spec(spec)
        sys.modules["tiles"] = bm_tiles
        spec.loader.exec_module(bm_tiles)
        # 引擎全套：把运行时可能延迟导入 tiles 的模块全部预热在窗口内，
        # 否则窗口关闭后 fan.py 等函数内 `from tiles import rank_of` 会拿到识别侧 tiles。
        import rules as _rules
        import game as _game
        import shanten as _shanten
        import read as _read
        import phase as _phase
        import fan as _fan
        import record as _record
        import situation as _situation
        import policy as _policy
        # 搭子级读牌（§30）：read_tiles/shape_read 依赖引擎版 tiles（full_deck/rank_of），
        # 必须在加载窗口内从文件预热，否则窗口关闭后绑定到识别侧 tiles 会失真。
        _tools_dir = os.path.join(_BM_DIR, "tools")
        if _tools_dir not in sys.path:
            sys.path.insert(0, _tools_dir)
        def _load_tool(name, fname):
            sp = importlib.util.spec_from_file_location(name, os.path.join(_tools_dir, fname))
            m = importlib.util.module_from_spec(sp)
            sys.modules[name] = m
            sp.loader.exec_module(m)
            return m
        sys.modules.pop("read_features", None)  # §46 训练读牌特征（read_tiles 模型依赖）
        sys.modules.pop("read_tiles", None)
        sys.modules.pop("shape_read", None)
        sys.modules.pop("unseen_pool", None)
        sys.modules.pop("rare_read", None)
        sys.modules.pop("qing_read", None)
        sys.modules.pop("fast_read", None)
        sys.modules.pop("duidui_read", None)
        sys.modules.pop("dragon_read", None)
        sys.modules.pop("yaojiu_read", None)
        sys.modules.pop("qidui_read", None)
        sys.modules.pop("elimination_read", None)  # §47 时序排除读牌
        sys.modules.pop("tile_pool_read", None)  # §48 精细化牌池读牌
        sys.modules.pop("hand_infer", None)  # §49 排列组合推断器
        sys.modules.pop("minefield_read", None)  # §49.13a 没断张雷区门
        sys.modules.pop("ting_progress", None)  # §49.13b 听牌进度条
        sys.modules.pop("big_hand_judge", None)  # §49.14 综合大牌疑似度(防守开关)
        sys.modules.pop("own_hand_baseline", None)  # §49.15 自建基调(做大/快跑·利益危险裁决)
        sys.modules.pop("selfdraw_value", None)  # §49.16 自摸价值(3家给分·真值率)
        sys.modules.pop("fan_condition", None)  # §49.17 番型做成条件确认(进攻侧·先清一色)
        sys.modules.pop("route_switch", None)  # §49.22 思路转换(16/32分大番才改出牌)
        sys.modules.pop("penggang_decision", None)  # §49.25 分牌型碰杠决策矩阵
        sys.modules.pop("fan_stack", None)  # §49.26 叠加番利益最大化
        sys.modules.pop("ting_choice", None)  # §49.27 听口利益最大化评估
        sys.modules.pop("ting_fold", None)  # §49.28 进攻性弃听搏番
        sys.modules.pop("incoming_value", None)  # §49.29 A2进张价值表(弃平胡搏大番)
        sys.modules.pop("joint_arbitrate", None)  # §49.36 B2三维联合裁决(做大/胡率/安全仲裁)
        _rf_mod = _load_tool("read_features", "read_features.py")  # §46 先于 read_tiles
        _rt_mod = _load_tool("read_tiles", "read_tiles.py")
        _sr_mod = _load_tool("shape_read", "shape_read.py")
        _up_mod = _load_tool("unseen_pool", "unseen_pool.py")
        _rr_mod = _load_tool("rare_read", "rare_read.py")
        _qr_mod = _load_tool("qing_read", "qing_read.py")
        _fr_mod = _load_tool("fast_read", "fast_read.py")
        _dr_mod = _load_tool("duidui_read", "duidui_read.py")
        _gn_mod = _load_tool("dragon_read", "dragon_read.py")
        _yj_mod = _load_tool("yaojiu_read", "yaojiu_read.py")
        _qd_mod = _load_tool("qidui_read", "qidui_read.py")
        _el_mod = _load_tool("elimination_read", "elimination_read.py")  # §47 时序排除读牌
        _tp_mod = _load_tool("tile_pool_read", "tile_pool_read.py")  # §48 精细化牌池读牌
        _hi_mod = _load_tool("hand_infer", "hand_infer.py")  # §49 排列组合推断器
        _mf_mod = _load_tool("minefield_read", "minefield_read.py")  # §49.13a 没断张雷区门
        _tp2_mod = _load_tool("ting_progress", "ting_progress.py")  # §49.13b 听牌进度条
        _bh_mod = _load_tool("big_hand_judge", "big_hand_judge.py")  # §49.14 综合大牌疑似度
        _ohb_mod = _load_tool("own_hand_baseline", "own_hand_baseline.py")  # §49.15 自建基调
        _sv_mod = _load_tool("selfdraw_value", "selfdraw_value.py")  # §49.16 自摸价值
        _fc_mod = _load_tool("fan_condition", "fan_condition.py")  # §49.17 番型做成条件确认
        _rs_mod = _load_tool("route_switch", "route_switch.py")  # §49.22 思路转换
        _pgd_mod = _load_tool("penggang_decision", "penggang_decision.py")  # §49.25 分牌型碰杠决策
        _fs_mod = _load_tool("fan_stack", "fan_stack.py")  # §49.26 叠加番利益最大化
        _tc_mod = _load_tool("ting_choice", "ting_choice.py")  # §49.27 听口利益最大化评估
        _tf_mod = _load_tool("ting_fold", "ting_fold.py")  # §49.28 进攻性弃听搏番
        # §49.29 单项读牌三模块接线（2026-11-27）：A1手牌潜力 / 组合矩阵 / 后期细分
        _hp_mod = _load_tool("hand_potential", "hand_potential.py")
        _cr_mod = _load_tool("combo_read", "combo_read.py")
        _lgr_mod = _load_tool("late_game_read", "late_game_read.py")
        _iv_mod = _load_tool("incoming_value", "incoming_value.py")  # §49.29 A2进张价值表
        _ja_mod = _load_tool("joint_arbitrate", "joint_arbitrate.py")  # §49.36 B2三维联合裁决
        _mod.update(policy=_policy, game=_game, shanten=_shanten,
                    read=_read, phase=_phase, situation=_situation, tiles=bm_tiles,
                    rules=_rules, fan=_fan, record=_record,
                    read_tiles=_rt_mod, read_features=_rf_mod, shape_read=_sr_mod, unseen_pool=_up_mod,
                    rare_read=_rr_mod, qing_read=_qr_mod, fast_read=_fr_mod,
                    duidui_read=_dr_mod, dragon_read=_gn_mod, yaojiu_read=_yj_mod, qidui_read=_qd_mod,
                    elimination_read=_el_mod, tile_pool_read=_tp_mod, hand_infer=_hi_mod,
                    minefield_read=_mf_mod, ting_progress=_tp2_mod, big_hand_judge=_bh_mod,
                    own_hand_baseline=_ohb_mod, selfdraw_value=_sv_mod,
                    fan_condition=_fc_mod, route_switch=_rs_mod,
                    penggang_decision=_pgd_mod, fan_stack=_fs_mod,
                    ting_choice=_tc_mod, ting_fold=_tf_mod,
                    hand_potential=_hp_mod, combo_read=_cr_mod, late_game_read=_lgr_mod,
                    incoming_value=_iv_mod, joint_arbitrate=_ja_mod)
    finally:
        if saved is not None:
            sys.modules["tiles"] = saved
        else:
            sys.modules.pop("tiles", None)
    _mod["ok"] = True


# 引擎牌名（"1万"）与识别侧一致（0-26），统一用识别侧 tiles 转换（加载窗口外调用）
import tiles as _rt


def _to_int(seq):
    out = []
    for x in (seq or []):
        try:
            out.append(_rt.tile_from_str(str(x)))
        except Exception:
            pass
    return out


def _seat_pid(seat):
    """牌河 seat(left/top/right/center) -> 引擎 pid。center=自己=0。"""
    return {"center": 0, "self": 0, "left": 1, "top": 2, "right": 3}.get(seat, None)


def _build_game(rec):
    """由识别结果构造引擎 game 替身 + 自己 player；失败（无手牌/无缺门）返回 (None, None)。"""
    _load_engine()
    gmod = _mod["game"]

    hand = _to_int(rec.get("hand"))
    if not hand:
        return None, None
    # que 可能是四家 dict（snap 原始）或单个字符串（decision 传入）；自己取 center
    que_raw = rec.get("que")
    if isinstance(que_raw, dict):
        que_raw = que_raw.get("center") or que_raw.get("self")
    que = {"万": 0, "筒": 1, "条": 2}.get(que_raw)
    if que is None:
        # 引擎强依赖 que（打缺/花色过滤），猜一个最常见缺门不可靠，交回规则层更稳。
        return None, None

    # 构造 game 替身（绕开发牌流程）
    g = gmod.Game.__new__(gmod.Game)
    g.players = [gmod.Player(i) for i in range(4)]
    g.discards = []
    # 剩余牌数（识别层 remaining）：鸽笼必有推理/死听判断都依赖墙剩张数。
    # 真实 rec 用 remaining（不是 wall）；用占位元素填到对应长度即可（只看 len）。
    _remaining = rec.get("remaining", rec.get("wall", 0))
    try:
        _remaining = max(0, int(_remaining))
    except (TypeError, ValueError):
        _remaining = 0
    g.wall = [0] * _remaining
    g.draw_no = int(rec.get("draw_no") or 0)
    g.que_situation = {}
    g.exchange_public = dict(rec.get("exchange_public") or {})
    g.wall_start = 70
    g.dealer = 0
    g.hu_tiles = []            # 读牌可见张统计（胡牌张）
    g.hu_order = list(rec.get("hu_order") or [])
    g.discards_by = {i: [] for i in range(4)}
    g._river_claims = int(rec.get("river_claims") or 0)
    g.ended = False

    # 四家牌河：合并进 discards；座位映射到 pid
    pid_of = {}
    for seat, seq in (rec.get("river") or {}).items():
        pid = _seat_pid(seat)
        if pid is None:
            continue
        pid_of[pid] = seat
        ts = _to_int(seq)
        g.discards.extend(ts)
        g.discards_by[pid] = ts

    # 自己手牌/缺门/副露
    p = g.players[0]
    p.hand = list(hand)
    p.que = que
    p.won = bool((rec.get("hu") or {}).get("center"))
    p.melds = []
    p.ca_pending = []
    for m in ((rec.get("melds") or {}).get("self") or (rec.get("melds") or {}).get("center") or []):
        if not isinstance(m, dict):
            continue
        t = _to_int([m.get("tile", "")])
        if not t:
            continue
        kind = str(m.get("kind", "")).lower()
        mtype = "gang" if ("gang" in kind or "kong" in kind or "杠" in kind) else "peng"
        # 暗杠 from_river=False；碰/明杠/补杠 True（从牌河拿的那张要抵扣）
        from_river = not ("an" in kind or "暗" in kind)
        p.melds.append({"type": mtype, "tile": t[0], "kind": kind,
                        "from_river": from_river})

    # 门清状态从副露推：替身原来一律 ever_peng=False，等于告诉引擎"我没碰过"，
    # 而截图里明明摆着碰。引擎据此判断门清番/碰的意愿/进张权重，全错。
    # 这条不需要额外识别信息，副露本身就是证据（p_state 有值时下面会覆盖为真值）。
    p.ever_peng = any(m.get("type") == "peng" for m in p.melds)
    p.ever_ming_gang = any(m.get("type") == "gang" and "ming" in str(m.get("kind", ""))
                           for m in p.melds)

    # 诊断用「真身属性全恢复」：真身 p 上有一批影子（碰没碰过/摸了几次/刚摸哪张/
    # 当前分数/定缺打分/换三张全过程），替身默认全空，引擎读到的是"从没碰过、
    # 分数 0、没换过牌"的假人。线上 rec 没有 p_state，行为不变。
    _ps = rec.get("p_state") or {}
    if _ps:
        try:
            p.ever_peng = bool(_ps.get("ever_peng"))
            p.draw_times = int(_ps.get("draw_times") or 0)
            p.score = int(_ps.get("score") or 0)
            if _ps.get("que_scores"):
                p.que_scores = dict(_ps["que_scores"])
            if _ps.get("exchange_info"):
                p.exchange_info = dict(_ps["exchange_info"])
            for _k in ("just_drawn", "win_tile"):
                _v = _ps.get(_k)
                if _v not in (None, ""):
                    _t = _to_int([_v])
                    if _t:
                        setattr(p, _k, _t[0])
        except Exception:
            pass

    # 对手：副露填真值，手牌留空（未知）
    # 缺门用识别层的 que_by_seat（定缺是明牌，开局即定）——引擎的 big_threat /
    # solo_suit / 生章保护 / danger_cap 都依赖各家 que，写死 None 会让这些策略全失效。
    que_by_seat = rec.get("que_by_seat") or {}
    pid_to_seat = {1: "left", 2: "top", 3: "right"}   # 固定映射，不依赖牌河
    for pid in (1, 2, 3):
        seat = pid_to_seat[pid]
        q = g.players[pid]
        q.hand = []
        # 诊断用「开天眼」：rec.opp_hands 给了真手牌就填进去。只服务对照实验
        # （检验"替身差 72 分是不是因为看不见别人暗牌"），线上 rec 没有这个字段，
        # 走不到这里，行为不变。
        _oh = (rec.get("opp_hands") or {}).get(seat)
        if _oh:
            try:
                q.hand = _to_int(_oh)
            except Exception:
                q.hand = []
        q.won = bool((rec.get("hu") or {}).get(seat))
        q.melds = []
        # 各家缺门：que_by_seat 的 key 是 seat，转成引擎花色索引 0/1/2
        q.que = None
        qv = que_by_seat.get(seat)
        if qv in ("万", "筒", "条"):
            q.que = {"万": 0, "筒": 1, "条": 2}[qv]
        for m in ((rec.get("melds") or {}).get(seat) or []):
            if not isinstance(m, dict):
                continue
            t = _to_int([m.get("tile", "")])
            if not t:
                continue
            kind = str(m.get("kind", "")).lower()
            mtype = "gang" if ("gang" in kind or "kong" in kind or "杠" in kind) else "peng"
            from_river = not ("an" in kind or "暗" in kind)
            q.melds.append({"type": mtype, "tile": t[0], "kind": kind,
                            "from_river": from_river})

    # wall：用 remaining 反推长度，仅影响 phase（早/中/晚巡）
    try:
        rem = int(rec.get("remaining") or 0)
    except Exception:
        rem = 0
    # 诊断用「全真替身」：给了真牌墙就用真牌墙（顺序、张数都一致）。
    _wt = _to_int(rec.get("wall_tiles")) if rec.get("wall_tiles") else []
    if _wt:
        g.wall = _wt
    elif rem > 0:
        g.wall = [0] * min(rem, 70)   # 占位长度即可，phase_of 只看 len(wall)
    g.wall_start = max(70, len(g.wall))

    # 重算缺门局势：此前 g.que_situation 恒为 {}（写死），引擎的 demand 加权 /
    # 单行道（三家缺同一门→那门只有一家要）/ 生章保护全部失效——"三家缺万我收万
    # 还打万"的根因。定缺是明牌，四家 que 已知，直接调引擎 classify_que 算真实局势。
    ques = [pl.que for pl in g.players]   # pid 0..3，None=未知
    if all(q in (0, 1, 2) for q in ques):
        try:
            pol = _SP()
            g.que_situation = pol.classify_que(ques, g)
        except Exception as e:
            g.que_situation = {}

    # §49.38 局内路线状态：rec.game_plan 是定缺时算过一次的路线，随 rec 传下来。
    # 这里直接恢复到替身上，_ensure_plan 看到 route 非空就跳过重算——修"每手重判
    # 路线→中盘漂移→清一色做半截散架"。缺字段时完全退回旧行为。
    if _GAME_PLAN:
        gp = rec.get("game_plan")
        if isinstance(gp, dict) and gp.get("route"):
            try:
                p.plan = dict(gp.get("plan") or {})
                p.route = gp.get("route")
            except Exception:
                pass
    return g, p


def _ensure_plan(p, g, pol):
    """模拟引擎定缺后的路线规划：设 p.plan / p.route。

    真实 game 在定缺时调一次 plan_after_que（game.py:220），之后 choose_discard /
    choose_peng 全依赖该路线。截图替身没有定缺事件，故在这里惰性补上——
    实测 137 张真实手牌里 70% 因缺这一步出牌退化，必须补。
    """
    if getattr(p, "route", None) is not None:
        return
    try:
        plan = pol.plan_after_que(p, g)
        p.plan = plan
        p.route = plan.get("route", "normal")
    except Exception as e:
        print("[engine_adapter] plan_after_que 失败:", e)
        p.plan, p.route = {}, "normal"
    # 异门副露否决清一色（开关，默认关）：已摊明的副露若含非目标门，
    # 清一色物理上做不成——引擎算张数门槛时没扣副露花色，会把这种手误判成
    # route=big（清一色），进而吞掉本可做的一条龙。这里在源头纠正：
    #   有龙候选 → 降级为 dragon（让一条龙上位）；否则 → normal（回归牌效）。
    if _FOREIGN_MELD_NO_QING and p.route == "big":
        try:
            tiles_mod = _mod["tiles"]
            target = (p.plan or {}).get("best_suit")
            foreign = any(
                isinstance(m.get("tile"), int) and 0 <= m["tile"] < 27
                and tiles_mod.suit_of(m["tile"]) != target
                for m in (p.melds or [])
            )
            if foreign:
                others = [s for s in range(3) if s != p.que]
                dr = pol._dragon_candidate(p, others) if getattr(pol, "dragon_route", False) else None
                if dr is not None:
                    p.route = "dragon"
                    p.plan["route"] = "dragon"
                    p.plan["dragon_target"] = dr[0]
                    p.plan["dragon_cover"] = dr[1]
                    p.plan["dragon_cnt"] = dr[2]
                    p.plan["downgraded_from_big"] = True
                else:
                    p.route = "normal"
                    p.plan["route"] = "normal"
                    p.plan["downgraded_from_big"] = True
        except Exception as e:
            print("[engine_adapter] 异门副露降级失败:", e)


def read_risk_by_tile(rec):
    """读牌平局打破用：对每张手牌，算「打出去被某家吃住」的风险分（取三家最大）。

    复用引擎 read.suit_affinity：对手牌河里某门打得少(<30%非缺门牌)=他在做那门
    (affinity 1.5, 危险)；打得多(>70%)=他不要(affinity 0.6, 安全)；定缺门=0。
    只在关键决策点做"等价孤张之间换安全张"，绝不改主排序。

    返回 {牌名str: risk(float)}，risk 越大越危险。失败返回 {}。
    """
    try:
        _load_engine()
        g, p = _build_game(rec)
        if g is None:
            return {}
        read = _mod["read"]
        out = {}
        # 危险度明细：换牌没撞/碰2副的对手风险放大，撞牌的缩小（用户实战经验）。
        try:
            td = threat_detail_cached(rec, for_decision=True)
        except Exception:
            td = {}
        pid_seat = {1: "left", 2: "top", 3: "right"}
        mult = {1: 1.0}
        for pid, seat in pid_seat.items():
            pd = (td.get("players") or {}).get(seat) or {}
            lv = int(pd.get("level") or 1)
            mult[pid] = {0: 0.7, 1: 1.0, 2: 1.25, 3: 1.5}.get(lv, 1.0)
        # 课件①「打得越早，离他手牌越远」：对手早期牌河就打过某门、且对该门
        # affinity<1.0（打得多=不要这门高张），说明他手里捏不住这门高张——
        # 这张打出去他吃不住，把他从风险 max 候选中排除。risk 只降不升，
        # 只在等价孤张之间换安全张时生效，不动主排序。
        river_seat = rec.get("river_by_seat") or rec.get("river") or {}
        early_suits = {1: set(), 2: set(), 3: set()}
        for pid, seat in pid_seat.items():
            seq = _to_int(river_seat.get(seat) or [])
            if not seq:
                continue
            head = seq[:max(3, len(seq) // 3)]   # 前段牌河 = 早期
            for tt in head:
                try:
                    early_suits[pid].add(tt // 9)
                except Exception:
                    pass

        # 现物/筋：对手自己牌河里打过的牌 —— 他当时不要这张，正常听牌下不会再胡它。
        # 这是血战里唯一「截图直接可见、几乎零误判」的安全信号，原先完全没用上，
        # 导致换安全张时找不到真正的安全牌（所有牌都停在 1.0 基线）。
        # 不归零：血战改听常见，现物给 0.35（仍低于换牌安全线 0.7），筋打 85 折。
        _rsets = {pid: set(_to_int(river_seat.get(seat) or []))
                  for pid, seat in pid_seat.items()}
        # 默认关：150 场实测，现物把「risk>=2.0 组」的判别力从 +3.5 个点压到
        # +0.6 个点（现物降了风险，反而把真危险牌藏到报警线以下）。留着开关，
        # 将来若改做「现物=唯一安全出口」的硬判据再开。MJ_PRESENT=1 启用。
        _present_on = os.environ.get("MJ_PRESENT") == "1"

        def _suji(t, rset):
            """筋：他打过同门 x，则 t 若是 x±3，两面听时打不到。粗判，只降 15%。"""
            s, r = t // 9, t % 9
            for x in rset:
                if x // 9 != s:
                    continue
                if abs((x % 9) - r) == 3:
                    return True
            return False
        # 核心风险：每张牌取三家中最大的「做门倾向 × 威胁倍率」
        for t in set(p.hand):
            risk = 0.0
            suit_t = t // 9
            for pid in (1, 2, 3):
                q = g.players[pid]
                if getattr(q, "won", False) or q.que is None:
                    continue
                try:
                    r0 = read.suit_affinity(t, g, pid)
                    if _present_on and t in _rsets[pid]:
                        r0 = 0.35                     # 现物：他打过这张，基本不胡
                    elif _present_on and _suji(t, _rsets[pid]):
                        r0 = r0 * 0.85                # 筋：两面听打不到，轻微降
                    # 早期打过该门 + 倾向<1.0（不要高张）= 离手牌远，排除该家风险
                    if suit_t in early_suits[pid] and r0 < 1.0:
                        continue
                    risk = max(risk, r0 * mult.get(pid, 1.0))
                except Exception:
                    pass
            out[_rt.tile_str(t)] = risk
        # L1 具体不现张危险度（课件「万子不现的二六七万非常危险」）：
        # 竞争门（≥2 家对手不缺=我在收）里，全场已现≤1 张的中张(4/5/6/7)，
        # 且我手里是单张 → 大概率被对手捏在手里做听，打出去危险，上调风险。
        # 只影响等价孤张换安全张，不动主排序。
        try:
            emod = _mod["tiles"]
            from collections import Counter
            seen = Counter()
            for seq in (rec.get("river") or {}).values():
                for tt in (_to_int(seq) or []):
                    seen[tt] += 1
            for m in ((rec.get("melds") or {}).get("self") or
                      (rec.get("melds") or {}).get("center") or []):
                if isinstance(m, dict):
                    for tt in (_to_int([m.get("tile", "")]) or []):
                        seen[tt] += 1
            # 竞争门 + 有对手在做该门：才算"被捏着"，才算危险。
            # 单纯"不现"不够（可能是没人要的废张），必须与做门信号叠加——
            # 否则所有门的中张都被上调，就没有"安全张"可供换牌了。
            for t in set(p.hand):
                s = emod.suit_of(t)
                rank = emod.rank_of(t)
                making = any(
                    getattr(g.players[i], "que", None) != s and not getattr(g.players[i], "won", False)
                    and read.suit_affinity(t, g, i) >= 1.2
                    for i in (1, 2, 3)
                )
                if making and 3 <= rank <= 6 and seen.get(t, 0) <= 1:
                    key = _rt.tile_str(t)
                    out[key] = max(out.get(key, 0.0), 1.4)
            # L1b 数牌定量（课件3「数牌实战」：26+8=34→牌墙剩2张→打任何张都胡不到）：
            # 两家同门竞争（我做该门≥4张 + 有对手在做该门），某张牌全场已见≥3张
            # （牌河+副露+我手牌）→ 对手手里最多捏1张，打出去胡不到=安全，risk 下调。
            # 这是 L1「不现张危险」的镜像：一个是"没现=被捏着危险"，一个是"现多了=安全"。
            # 只降不升、只在等价孤张换安全张时生效，不动主排序。
            for t in set(p.hand):
                s = emod.suit_of(t)
                my_suit_cnt = sum(1 for tt in p.hand if emod.suit_of(tt) == s)
                making = any(
                    getattr(g.players[i], "que", None) != s and not getattr(g.players[i], "won", False)
                    and read.suit_affinity(t, g, i) >= 1.2
                    for i in (1, 2, 3)
                )
                full_seen = seen.get(t, 0) + p.hand.count(t)  # 牌河+副露+我手牌
                if making and my_suit_cnt >= 4 and full_seen >= 3:
                    key = _rt.tile_str(t)
                    out[key] = min(out.get(key, 0.0), 0.7)
        except Exception:
            pass
        # =====§39 清一色大分防守：把清一色危险张并入 risk=====
        # 清一色=大分(4~8倍)，放铳=负大分，损失远大于弃胡/换牌成本。
        # danger_by_tile 的 danger=conf*3：独占大清 0.91→2.73(≥弃胡门槛2.0)，
        # 两家小清 0.59~0.67→1.77~2.01(换牌门槛1.3、多数<弃胡2.0)。
        # 于是下游天然分流：大清→_reversal_guard 弃胡避铳；小清/素清→只换等价孤张；
        # 我牌大→_reversal_guard 的 not big_ok 守卫挡住，不弃。
        try:
            _qd = (td.get("qing") or {}).get("danger_by_tile") or {}
            for _name, _info in _qd.items():
                _d = float((_info or {}).get("danger") or 0.0)
                if _d > 0:
                    out[_name] = max(out.get(_name, 0.0), _d)
        except Exception:
            pass
        # =====§40 碰碰胡大分防守：把碰碰胡危险张并入 risk=====
        # 碰碰胡基础2番、带杠(根)+1番、金钩钓+1番=大胡(4倍)，放铳=负大分。
        # danger_by_tile 的 danger=conf*2.5：大碰碰胡 conf 0.6~0.9→1.5~2.25，
        # 大胡(带杠)常达弃胡门槛2.0；素碰碰胡 conf 0.3~0.5→0.75~1.25 只够换孤张。
        # 下游天然分流同清一色：大碰碰胡→弃胡避铳；素碰碰胡→只换等价孤张；我牌大不弃。
        try:
            _dd = (td.get("duidui") or {}).get("danger_by_tile") or {}
            for _name, _info in _dd.items():
                _d = float((_info or {}).get("danger") or 0.0)
                if _d > 0:
                    out[_name] = max(out.get(_name, 0.0), _d)
        except Exception:
            pass
        # =====§41 一条龙防守：把一条龙危险张并入 risk=====
        # 一条龙基础2番(素胡)，加番(门清+1/绝张+1/卡心5+1)用户口径"只标注"——
        # 绝张少见、卡5看存量、无真值样本，不据此提前弃胡。
        # danger_by_tile 的 danger=conf*2.0：conf 0.35~0.85→0.7~1.7 <弃胡门槛2.0，
        # 故只触发 _read_tiebreak 换等价孤张，不进 _reversal_guard 弃胡。
        # decision.py 无需改（一条龙不并入 _big_suits）。
        try:
            _dg = (td.get("dragon") or {}).get("danger_by_tile") or {}
            for _name, _info in _dg.items():
                _d = float((_info or {}).get("danger") or 0.0)
                if _d > 0:
                    out[_name] = max(out.get(_name, 0.0), _d)
        except Exception:
            pass
        # =====§42 七对大分防守：把七对高危张并入 risk=====
        # 七对基础3番(七对2+天然门清1)=大胡，龙七对4番、清/将七对5番。
        # 我手里的"全场未见的单钓候选牌"打出=直接送七对胡(点炮级最高危)，
        # danger_by_tile 的 danger>=2.4 >弃胡门槛2.0 → _reversal_guard 触发弃胡。
        # 排除三条(用户口径)：①绝张(牌河3+我手1,unseen0)安全；②他自己打过=没靠张；
        #   ③暗张被别家凑顺子(读牌结构含它)→不在七对家手里。高危=其余未见单钓候选。
        # 七对无副露门概念(全程不碰)，高危是具体牌，按牌名并入 risk 即可，
        # alt 走普通 risk<=1.05 路径换安全孤张；我牌大 big_ok 守卫挡住不弃。
        try:
            _qd42 = (td.get("qidui") or {}).get("danger_by_tile") or {}
            for _name, _info in _qd42.items():
                _d = float((_info or {}).get("danger") or 0.0)
                if _d > 0:
                    out[_name] = max(out.get(_name, 0.0), _d)
        except Exception:
            pass
        # =====§44 19(全幺九)大分防守：把19高危张并入 risk=====
        # 全幺九 quanyao=3番大胡(fan.py)，我手里的幺九打出若"刚好缺我这张让他胡"
        # =点炮送胡。danger_by_tile 分级：最高危(绝张在我手/仅剩1张未见)=max(conf*2.5,2.4)
        # 过弃胡门槛2.0→弃胡；普通危险=conf*2.0(<=1.6)只换等价孤张。
        # 注意19的"绝张在我手=最高危"与七对相反但正确：19等顺子边张(手里没那张)，
        # 七对等配对(手里已有1张)——勿照搬七对§42的绝张安全纠错。
        # 我牌大 big_ok 守卫挡住不弃。
        try:
            _yj44 = (td.get("yaojiu") or {}).get("danger_by_tile") or {}
            for _name, _info in _yj44.items():
                _d = float((_info or {}).get("danger") or 0.0)
                if _d > 0:
                    out[_name] = max(out.get(_name, 0.0), _d)
        except Exception:
            pass
        # =====§49.39 读牌反推听张并入 risk（用户 2026-12-02）=====
        # 诉求："拆对/拆搭、尤其中期碰后打出的牌 → 反推他听哪张 → 拿去防"。
        # 红线：只防大番。平胡一律不跑读牌、不改牌；只有 _big_guard（big_hand
        # 疑似度≥阈值，覆盖清/碰/金钩钓/七对/19/杠多）打开时才接这条线。
        # 接线只喂 read_risk_by_tile 的 risk 字典——下游换孤张/弃叫各自有闸：
        #   · 换孤张：只换等价孤张，不牺牲牌效（=用户说的"同效率牌章的改"）；
        #   · 弃叫：_reversal_guard 已有 big_hand 否决闸，平胡不会弃叫。
        # 因此这里并入的高危听张，大番时才可能触发代价型防守，平胡完全无感。
        # 带开关 MJ_LISTEN_WIRE=0 可关；读牌失败静默跳过，不影响主风险。
        if os.environ.get("MJ_LISTEN_WIRE", "1") == "1":
            try:
                _bh = (td.get("big_hand") or {})
                _bps = _bh.get("players") or []
                _th = float(_bh.get("threshold") or 0.4)
                _top_sus = max((float((x or {}).get("suspicion") or 0) for x in _bps),
                               default=0.0)
                if _bps and _top_sus >= _th:  # 大番闸：平胡不跑读牌
                    _el = _mod.get("elimination_read")
                    if _el and hasattr(_el, "analyze"):
                        # 只挑疑似度最高那家读——大番威胁通常集中一家，避免三家全跑。
                        _who = max(_bps, key=lambda x: float((x or {}).get("suspicion") or 0))
                        _seat = _who.get("seat") or _who.get("who")
                        _pid = {"left": 1, "top": 2, "right": 3}.get(_seat)
                        if _pid is None:
                            try:
                                _pid = int(_seat)
                            except Exception:
                                _pid = None
                        if _pid in (1, 2, 3):
                            _xun = int((td.get("xun") or 0))
                            _er = _el.analyze(g, 0, _pid, xun=_xun) or {}
                            _wd = _er.get("wait_dist") or []
                            if _wd:
                                _top = float(_wd[0].get("score") or 0)
                                _hot = 0
                                for _w in _wd:
                                    _sc = float(_w.get("score") or 0)
                                    if _sc < max(1e-9, _top * 0.55):
                                        continue
                                    _ti = int(_w.get("tile") or -1)
                                    if not (0 <= _ti < 27):
                                        continue
                                    _nm = _rt.tile_str(_ti)
                                    if _nm not in out:   # 只标我手里真有的牌
                                        continue
                                    # score 归一到 risk 尺度：清/碰 danger 的常量级(2.0+)，
                                    # 让高置信听张达到换孤张门槛(1.3)/弃叫门槛(2.0)的量级。
                                    _lvl = min(2.6, 1.1 + _sc)
                                    out[_nm] = max(out[_nm], _lvl)
                                    _hot += 1
                                if _hot:
                                    print("[listen_wire] big=%s pid=%s 听张并入%d张: %s" % (
                                        _who.get("seat"), _pid, _hot,
                                        ",".join(_rt.tile_str(int(w["tile"]))
                                                 for w in _wd[:3])))
            except Exception as _e:
                print("[engine_adapter listen_wire]", _e)
        return out
    except Exception as e:
        print("[engine_adapter] read_risk_by_tile 失败:", e)
        return {}


def engine_defense_detail(rec):
    """共享对手概率快照（课件「排除法」的数学化）。

    把引擎 read.ron_risk_expected 暴露给决策层：打某张牌被胡的概率
    = 对手听牌概率 × 听这张的概率（做门倾向 affinity + 筋线 suji +
    剩余张）× 点炮赔率。这正是课件「根据出张逐一排除、收敛到最大概率」
    的_engine版。危险度与前瞻共用这一份概率，实现「同一份算牌同时驱动
    避炮与追听」——这是攻守一体的数据基础。

    返回:
      ok, xun,
      tiles: {牌名: {ron(0-1), beishu(期望赔率), risk_ev(ron*beishu),
                     sh_after(打出此牌后的向听数)}}
      ron_map: {牌名: ron}
    失败返回 ok=False，调用方原样回退。
    """
    res = {"ok": False, "xun": 0, "tiles": {}, "ron_map": {}}
    try:
        _load_engine()
        g, p = _build_game(rec)
        if g is None:
            return res
        read = _mod["read"]
        shmod = _mod["shanten"]
        ph = _mod["phase"].phase_of(g)
        try:
            res["xun"] = int(ph.get("xun") or 0)
        except Exception:
            res["xun"] = 0
        base = shmod.hand_counts(p.hand, drop_suit=p.que)
        m = len(p.melds or [])
        for t in set(p.hand):
            try:
                ron, beishu = read.ron_risk_expected(t, p, g)
            except Exception:
                ron, beishu = 0.0, 0.0
            cc = list(base)
            if cc[t] > 0:
                cc[t] -= 1
            try:
                sh_after = shmod.shanten(cc, m)
            except Exception:
                sh_after = 99
            name = _rt.tile_str(t)
            res["tiles"][name] = {
                "ron": round(float(ron), 3),
                "beishu": round(float(beishu), 2),
                "risk_ev": round(float(ron) * float(beishu), 3),
                "sh_after": int(sh_after),
            }
            res["ron_map"][name] = round(float(ron), 3)
        res["ok"] = True
        return res
    except Exception as e:
        print("[engine_adapter] defense_detail 异常:", e)
        return res


def engine_big_route(rec):
    """引擎定缺后规划的"大牌路线"，供 decision 层做「大牌优先」守卫。

    返回 dict：
      route : 'big'(清一色) / 'duidui'(碰碰胡) / 'dragon'(一条龙) / 'fast' / 'normal' / None
      plan  : 引擎的完整规划（张数、向听、demand 等），失败为 {}
    只有引擎自己判定要走大牌路线时才非空——它已含张数门槛、向听门槛、
    七对上界、一条龙排除等训练验证过的严格判据，能挡住"假大牌"。
    """
    try:
        g, p = _build_game(rec)
        if g is None:
            return {"route": None, "plan": {}}
        pol = _SP()
        _ensure_plan(p, g, pol)
        return {"route": getattr(p, "route", None), "plan": getattr(p, "plan", {}) or {}}
    except Exception as e:
        print("[engine_adapter] engine_big_route 异常:", e)
        return {"route": None, "plan": {}}


def engine_discard(rec):
    """输入识别结果，返回引擎选的"打哪张"牌名；失败返回 None（交回规则层）。"""
    g, p = _build_game(rec)
    if g is None:
        return None
    pol = _SP()
    _ensure_plan(p, g, pol)
    d = pol.choose_discard(p, g)
    if isinstance(d, int) and 0 <= d < 27:
        return _rt.tile_str(d)
    return None


def engine_discard_fast(rec):
    """§49.24 平胡快跑打法：关掉所有"做大路线"开关，只按纯牌效选牌。

    用户口径：牌型不利(缺/副露/牌河/摸不上来/关键张打完)→ 不硬做，改平胡快跑避险。
    engine_discard 的 SimplePolicy 默认 color_push/duidui_route/dragon_route 全开，
    会为清一色强推/碰碰胡不拆对/一条龙护骨架而牺牲牌效——这些正是"硬做"的来源。
    这里把三条做大路线关掉，choose_discard 落到 _pick_by_phase(纯进张/危险度牌效)，
    就是快跑打法。打缺阶段仍照常(快跑也要先定缺)。失败返回 None(交回原打法)。
    """
    try:
        g, p = _build_game(rec)
        if g is None:
            return None
        pol = _SP(color_push=False, duidui_route=False, dragon_route=False)
        _ensure_plan(p, g, pol)
        # 清掉引擎在大牌路线上给的骨架保护意图，防止残留 influence
        for attr in ("route",):
            try:
                setattr(p, attr, "fast")
            except Exception:
                pass
        d = pol.choose_discard(p, g)
        if isinstance(d, int) and 0 <= d < 27:
            return _rt.tile_str(d)
    except Exception as e:
        print("[engine_adapter] engine_discard_fast 异常:", e)
    return None


def engine_gang(rec):
    """输入识别结果，返回引擎主张的杠 [{'kind','tile'}, ...]；无杠/失败返回 []。

    kind: an=暗杠 / bu=补杠 / ca=擦杠（引擎"能杠就杠"策略，负向判据默认全关）。
    只对"自己回合的杠"作答；明杠（别人打出）依赖'这张谁打的'截图拿不到，不在此处理。
    """
    g, p = _build_game(rec)
    if g is None:
        return []
    cnt = [0] * 27
    try:
        _ensure_plan(p, g, _SP())
    except Exception:
        pass
    for t in p.hand:
        cnt[t] += 1
    opts = []
    # 暗杠：手里某牌 4 张
    for t in range(27):
        if cnt[t] == 4:
            opts.append({"kind": "an", "tile": t, "from_river": False})
    # 补杠：已有碰副露，且手里又摸到第 4 张
    for m in (p.melds or []):
        if not isinstance(m, dict):
            continue
        mt = m.get("tile")
        if m.get("type") == "peng" and isinstance(mt, int) and 0 <= mt < 27 and cnt[mt] >= 1:
            opts.append({"kind": "bu", "tile": mt, "from_river": True})
    if not opts:
        return []
    try:
        pol = _SP()
        pick = pol.choose_self_gang(p, opts, g)
        if pick and "tile" in pick:
            return [{"kind": pick.get("kind", "an"), "tile": _rt.tile_str(pick["tile"])}]
    except Exception as e:
        print("[engine_adapter] 杠决策异常:", e)
    return []


def engine_gang_breaks_tenpai(rec, tile_name):
    """这次补杠/暗杠是否会把手牌从「听牌」拆成「不听」。

    真实反例（用户实战）：手里 3万4万5万6万9万 + 副露杠1万/碰4万/碰8万，
    打 9万 即听 3万/6万；引擎却因"碰4万后又摸4万"主张补杠4万——拿走手里
    那张4万后剩 3万5万6万9万，从听牌退到 1 向听。为几十块杠钱拆掉一手听牌，
    正是用户反复报的"杠开把牌打掉/不让杠6万"同源问题。

    用引擎自己的 shanten 判定，规则结构与引擎一致：
      · 当前手牌已听(0) 且 杠后不听(>0) → True（拆听，不该杠）
      · 其余情况（本来就未听，或杠后仍听）→ False（不拦）
    拿不准（引擎不可用）时返回 False，交回原逻辑，不误伤正常杠。
    """
    try:
        g, p = _build_game(rec)
        if g is None:
            return False
        shmod = _mod.get("shanten")
        if shmod is None:
            return False
        tile = None
        for t in range(27):
            if _rt.tile_str(t) == tile_name:
                tile = t
                break
        if tile is None:
            return False
        m = len(p.melds or [])
        before = shmod.shanten(shmod.hand_counts(p.hand, drop_suit=p.que), m)
        if before != 0:
            return False  # 当前没听牌，谈不上"拆听"
        # 判这次杠是补杠(已有碰,净拿1张,副露不变)还是暗杠(拿4张,+1组)
        kind = "bu"
        for mm in (p.melds or []):
            if isinstance(mm, dict) and mm.get("tile") == tile and mm.get("type") == "peng":
                kind = "bu"
                break
        else:
            if p.hand.count(tile) >= 4:
                kind = "an"
        take = 1 if kind == "bu" else 4
        dm = 0 if kind == "bu" else 1
        hand2 = list(p.hand)
        for _ in range(min(take, hand2.count(tile))):
            hand2.remove(tile)
        after = shmod.shanten(shmod.hand_counts(hand2, drop_suit=p.que), m + dm)
        return after > 0
    except Exception as e:
        print("[engine_adapter] 杠拆听判定异常:", e)
        return False


def _peng_feeds_solo_guard(g):
    """碰牌喂「独收门对手」守卫（实战反馈：下家独收万，碰了让他多摸不划算）。

    我的缺门恰好是某未胡对手的独收门（3v1 单行道里唯一要这门的人）时，
    碰牌会加速这门牌流向他、让他多摸，碰牌从严：一律不碰（碰还丢门清 1 番）。
    只读 g.que_situation / g.players 现成信号，不改内核 choose_peng，不碰 policy.py。
    """
    try:
        sit = g.que_situation or {}
        demand = sit.get("demand") or {}
        my_que = getattr(g.players[0], "que", None)   # 引擎花色索引 0万/1筒/2条
        if my_que is None or demand.get(my_que) != 1:
            return False
        # 唯一要这门的是某未胡对手（他不缺 my_que）
        return any(getattr(g.players[i], "que", None) != my_que and not g.players[i].won
                   for i in (1, 2, 3))
    except Exception:
        return False


def _peng_gain_ting(p, t, g, pol):
    """碰完是否「直接听牌」——喂独收门时的放行条件：明确推进牌效才碰。

    复现 choose_peng 内部的碰后向听计算，取碰后最优弃牌的向听==0 即听牌。
    只做这一件事，不改内核、不改番型判断。异常一律 False（保守，不因误判放行）。
    """
    try:
        shmod = _mod["shanten"]
        emod = _mod["tiles"]
        m = len(p.melds)
        after = list(p.hand)
        after.remove(t)
        after.remove(t)
        ac = shmod.hand_counts(after, drop_suit=p.que)
        for x in sorted(set(after)):
            if emod.suit_of(x) == p.que:
                continue
            c2 = list(ac)
            c2[x] -= 1
            if shmod.shanten(c2, m + 1) == 0:
                return True
        return False
    except Exception:
        return False


def engine_peng_tiles(rec):
    """返回引擎认为「值得碰」的牌名列表（对每个手里的对子问 choose_peng）。

    用引擎训练成果（listen_only/向听/uk/生章保护/对对胡/一条龙路线）替代
    「有对子就列」的旧规则。失败返回 None（调用方回退旧规则，保证不崩）。
    """
    g, p = _build_game(rec)
    if g is None:
        return None
    cnt = [0] * 27
    for t in p.hand:
        cnt[t] += 1
    cands = [t for t in range(27) if cnt[t] >= 2]
    if not cands:
        return []
    ok = []
    try:
        pol = _SP()
        _ensure_plan(p, g, pol)
        guard = _peng_feeds_solo_guard(g)
        for t in cands:
            # choose_peng 只读 p.hand / p.route / game，tile 是"别人打的那张"
            if pol.choose_peng(p, t, g):
                if guard and not _peng_gain_ting(p, t, g, pol):
                    # 喂独收门对手时不一刀切：碰完能直接听牌=明确推进牌效，放行；
                    # 只是白赚面子/维持向听的小增益则否决——风险大且该快跑。
                    continue
                ok.append(_rt.tile_str(t))
        return ok
    except Exception as e:
        print("[engine_adapter] 碰决策异常:", e)
        return None


def _build_open_game(hand_tiles, que=0):
    """定缺/换三张阶段的轻量替身：13 张手牌，无牌河/副露，que 仅占位（不算缺门）。"""
    _load_engine()
    gmod = _mod["game"]
    g = gmod.Game.__new__(gmod.Game)
    g.players = [gmod.Player(i) for i in range(4)]
    g.discards = []; g.discards_by = {i: [] for i in range(4)}
    g.wall = [0] * 55; g.wall_start = 70; g.draw_no = 0
    g.que_situation = {}; g.exchange_public = {}; g.dealer = 0
    g.hu_tiles = []; g.hu_order = []; g._river_claims = 0; g.ended = False
    p = g.players[0]
    p.hand = _to_int(hand_tiles)
    p.que = que; p.won = False; p.melds = []; p.ca_pending = []
    for pid in (1, 2, 3):
        g.players[pid].hand = []; g.players[pid].melds = []
        g.players[pid].won = False; g.players[pid].que = None
    return g, p


def engine_que(hand_tiles):
    """定缺建议：返回引擎 choose_que 算出的缺门花色名（万/条/筒）；失败 None。"""
    try:
        g, p = _build_open_game(hand_tiles)
        pol = _SP()
        q = pol.choose_que(p, g)
        if isinstance(q, int) and 0 <= q < 3:
            return ["万", "筒", "条"][q]
    except Exception as e:
        print("[engine_adapter] 定缺决策异常:", e)
    return None


def engine_exchange(hand_tiles):
    """换三张建议：返回引擎 choose_exchange 算出的 3 张牌名；失败 None。"""
    try:
        g, p = _build_open_game(hand_tiles)
        pol = _SP()
        out = pol.choose_exchange(p, g)
        names = [_rt.tile_str(int(t)) for t in (out or [])]
        return names if len(names) == 3 else None
    except Exception as e:
        print("[engine_adapter] 换三张决策异常:", e)
    return None


def engine_exchange_detail(hand_tiles, pick=None):
    """换三张：返回 {'out': [3张牌名], 'info': 换牌档案（可序列化）}；失败 None。

    pick="count" → 张数最少那一门优先；不传 → 引擎原默认（价值优先）。
    旧函数 engine_exchange 行为不变，新流程自己指定口径。

    为什么要把 info 一起带走：定缺阶段手牌已经换过了，那时再调 choose_exchange
    看到的是一副新牌，会算出另一套结论。所以"我换的哪门、换出什么、换之前三门
    各几张"必须在这一刻原样存下来，等换了牌再拿来复盘。
    """
    try:
        g, p = _build_open_game(hand_tiles)
        pol = _SP(**({"exchange_pick": pick} if pick else {}))
        out = pol.choose_exchange(p, g)
        names = [_rt.tile_str(int(t)) for t in (out or [])]
        if len(names) != 3:
            return None
        info = dict(getattr(p, "exchange_info", None) or {})
        info["suit"] = int(info["suit"]) if info.get("suit") is not None else None
        info["tiles"] = [_rt.tile_str(int(t)) for t in (info.get("tiles") or [])]
        info["counts"] = {int(k): int(v) for k, v in (info.get("counts") or {}).items()}
        info["cost"] = {int(k): float(v) for k, v in (info.get("cost") or {}).items()}
        return {"out": names, "info": info}
    except Exception as e:
        print("[engine_adapter] 换三张(详细)异常:", e)
    return None


def engine_after_exchange(hand_after, info, received):
    """换完之后复盘：撞车 / 目标门 / 路线。返回可序列化 dict；失败 None。

    hand_after : 换完之后的 13 张（识别层拍的）
    info       : 换三张那一刻 engine_exchange_detail 给的档案
    received   : 换进来的 3 张（前后两帧手牌 diff 得出，见 huan_ding.infer_in）
    """
    try:
        g, p = _build_open_game(hand_after)
        pol = _SP()
        p.exchange_info = dict(info or {})
        p.exchange_info["suit"] = int(p.exchange_info.get("suit") or 0)
        info2 = pol.after_exchange(p, _to_int(received), g)
        _sn = ["万", "筒", "条"]
        _bs = info2.get("best_suit")
        return {
            "crash": bool(info2.get("crash")),
            "crash_tiles": [_rt.tile_str(int(t)) for t in (info2.get("crash_tiles") or [])],
            "route": info2.get("route"),
            "best_suit": _sn[int(_bs)] if isinstance(_bs, int) else "",
            "best_count": int(info2.get("best_count") or 0),
            "lone": int(info2.get("lone") or 0),
            "in_counts": {_sn[int(k)]: int(v) for k, v in (info2.get("in_counts") or {}).items()},
            "counts_after": {_sn[i]: int(v) for i, v in enumerate(info2.get("counts_after") or [])},
        }
    except Exception as e:
        print("[engine_adapter] 换牌复盘异常:", e)
    return None


def engine_que_after_exchange(hand_after, out_suit, received, anti=True):
    """换回 3 张之后的定缺：把「换回来的是不是我换出那门」告诉引擎。

    我换出条、换回来还是条 → 换给我的那家也把条换出来了 → 两家都觉得这门
    没用。这时正常定缺会让两家同缺一门，等于给另外两家各让出一条单行道。
    引擎本来就有「撞车反缺」这条规则（choose_que 的 que_anti 分支），
    但默认是关的 —— 也就是说：**换回来什么，定缺根本不看**。

    anti : 是否允许撞车反缺。False 时退回"只看手牌价值"的老做法。
    """
    try:
        g, p = _build_open_game(hand_after)
        _os = int(out_suit) if out_suit is not None else None
        _got = _to_int(received or [])
        crash = bool(_os is not None and any(t // 9 == _os for t in _got))
        # from_pid 用占位 1：单人视角看不到谁换给我的，但我收到的牌就是他换出的，
        # 所以他必然也撞车。这条是推断，不是看见。
        g.exchange_public = {0: {"crash": crash, "ex_suit": _os, "from_pid": 1},
                             1: {"crash": crash}}
        pol = _SP(que_anti=bool(anti))
        q = pol.choose_que(p, g)
        if not isinstance(q, int) or not (0 <= q < 3):
            return None
        return {
            "que": ["万", "筒", "条"][q],
            "crash": crash,
            "anti_applied": bool(getattr(p, "que_anti_applied", False)),
            "scores": {["万", "筒", "条"][s]: v for s, v in (p.que_scores or {}).items()},
        }
    except Exception as e:
        print("[engine_adapter] 换后定缺异常:", e)
    return None


def engine_big_threat(rec):
    """是否有人在做大牌（引擎 read.big_threat_early）。

    判据：对手副露≥2 副 / 牌河非缺门某门≥70% / 某门三家缺(一家独享 solo_suit)。
    全靠识别层已有的四家副露、牌河、缺门（que_by_seat）——截图信息完全支撑。
    返回 (bool, 理由)；无法判断时返回 (False, "")。
    """
    try:
        _load_engine()
        rmod = _mod["read"]
        # big_threat 只依赖对手的副露/牌河/缺门，不依赖自己缺门；
        # 但 _build_game 要求自己有缺门，没有就用占位补一个（不影响对手威胁判断）。
        r2 = dict(rec)
        if not r2.get("que") and not (r2.get("que_by_seat") or {}).get("center"):
            r2["que"] = "万"
        g, p = _build_game(r2)
        if g is None:
            return False, ""
        fn = rmod.big_threat_early
        if fn(g, p):
            # 细分一下理由，便于给用户解释
            if rmod.big_threat(g, p):
                return True, "对手副露≥2副或牌河集中一門"
            if rmod.solo_suit(g, p):
                return True, "某门三家缺、一家独享"
            return True, "有人早巡疑似做清一色/大牌"
        return False, ""
    except Exception as e:
        print("[engine_adapter] big_threat异常:", e)
        return False, ""


# ---------------------------------------------------------------------------
# 多步前瞻算牌：站在「赢积分」而非「跑得快」的立场，权衡平胡 vs 大牌
# ---------------------------------------------------------------------------


def _heuristic_win_rate(sh, xun):
    """胡率表无样本时的兜底经验值（按向听 + 巡数粗估）。"""
    table = {0: 0.70, 1: 0.44, 2: 0.27, 3: 0.16, 4: 0.09}
    wr = table.get(max(0, int(sh)), 0.05)
    if xun <= 5:
        wr = min(0.95, wr * 1.15)
    elif xun >= 11:
        wr *= 0.6
    return wr




# 定缺格局位置评估表：tools/probe_que_patterns.py 穷举 600 局标定（决策链总纲 §24）
# (格局, 我方角色) -> 做成大牌%, 均分, 点炮率, 被大胡%。纯明牌先验，供综合判断。
_POSITION_TABLE = {
    ("3v1", "solo"):      dict(made=53.7, score=10.42, pao=34.3, bebig=22.4, stance="进攻做大"),
    ("3v1", "blocked"):   dict(made=17.4, score=-3.47, pao=47.8, bebig=32.8, stance="收着防守"),
    ("2v1v1", "dup_out"): dict(made=33.0, score=0.63, pao=44.7, bebig=27.6, stance="可进攻"),
    ("2v1v1", "dup_self"):dict(made=28.7, score=-0.63, pao=37.9, bebig=23.8, stance="偏保守"),
    ("2v2", "even"):      dict(made=29.8, score=0.00, pao=39.8, bebig=25.9, stance="常规"),
}


def _position_lookup(pat, role):
    row = _POSITION_TABLE.get((pat, role))
    if row is None:
        return {"pattern": pat, "role": role, "stance": "常规", "known": False}
    return {"pattern": pat, "role": role, "known": True, **row}


# ---------------------------------------------------------------------------
# 稀有牌型读牌（决策链总纲 §29）：七对/一条龙/19/卡5/绝张
# 阈值由 blood_mahjong/tools/probe_rare_patterns.py 真实分布标定。
# 诚实分层：绝张=纯牌河硬信息；七对/龙/19/卡5=真人逻辑规则提示（引擎不主动做，
#          引擎数据无法验证真人准确率，只作提示不改出牌）。
# ---------------------------------------------------------------------------
def _rare_read(rec, emod):
    """返回 {juezhang:[牌名], dead:[牌名], players:{seat:[{pattern,conf,reason}]}}。"""
    s2i = {"万": 0, "筒": 1, "条": 2}
    sn = "万筒条"
    qseat = rec.get("que_by_seat") or {}
    river = rec.get("river_by_seat") or rec.get("river") or {}
    melds = rec.get("melds") or {}
    hu = rec.get("hu") or {}
    hand = rec.get("hand") or []
    # 全场已见计数（int 0-26）：我手牌 + 四家牌河 + 四家副露 + 已胡牌
    seen = [0] * 27
    for t in _to_int(hand):
        if 0 <= t < 27:
            seen[t] += 1
    for seat in ("left", "top", "right", "center"):
        for t in _to_int(river.get(seat) or []):
            if 0 <= t < 27:
                seen[t] += 1
        for m in (melds.get(seat) or []):
            if not isinstance(m, dict):
                continue
            t = _to_int([m.get("tile", m.get("tiles", ["1万"])[0])])[0]
            if 0 <= t < 27:
                k = str(m.get("kind", "")).lower()
                typ = str(m.get("type", "")).lower()
                seen[t] += 4 if (typ == "gang" or "gang" in k or "kong" in k or "杠" in k) else 3
    for seat, tiles in (hu.items() if isinstance(hu, dict) else []):
        for t in _to_int(tiles if isinstance(tiles, list) else []):
            if 0 <= t < 27:
                seen[t] += 1
    def tname(t):
        return "%d%s" % (emod.rank_of(t), sn[emod.suit_of(t)])  # 引擎 rank_of 是 1-based
    juezhang = [tname(t) for t in range(27) if seen[t] == 3]   # 已见3张=只剩最后1张
    dead = [tname(t) for t in range(27) if seen[t] >= 4]        # 已出尽
    # 每家稀有牌型提示（规则，仅提示）
    players = {}
    for seat in ("left", "top", "right"):
        if hu.get(seat):
            continue
        qv = qseat.get(seat)
        que_i = s2i.get(qv) if isinstance(qv, str) else None
        seq = _to_int(river.get(seat) or [])
        nonq = [t for t in seq if que_i is None or emod.suit_of(t) != que_i]
        if len(nonq) < 4:
            continue
        n = len(nonq)
        suits = [emod.suit_of(t) for t in nonq]
        from collections import Counter as _C
        cs = _C(suits)
        top_s, top_n = max(cs.items(), key=lambda kv: kv[1])
        uniq = _C((emod.suit_of(t), emod.rank_of(t)) for t in nonq)
        single = sum(1 for v in uniq.values() if v == 1) / len(uniq)
        edge = sum(1 for t in nonq if emod.rank_of(t) in (1, 9)) / n
        mid = sum(1 for t in nonq if emod.rank_of(t) in (4, 5, 6)) / n  # 引擎 rank_of 1-based
        top_cover = len({emod.rank_of(t) for t in nonq if emod.suit_of(t) == top_s})
        top_ratio = top_n / n
        menqing = not any(
            (str(m.get("kind", "")).lower() in ("peng", "碰") or
             str(m.get("type", "")).lower() == "peng")
            for m in (melds.get(seat) or []) if isinstance(m, dict))
        out = []
        if menqing and single >= 0.90 and n >= 5:
            out.append(dict(pattern="七对", conf=round(min(0.7, 0.35 + 0.3 * (single - 0.90) / 0.10), 2),
                            reason="门清·牌河单张率%.0f%%高(打单留对)" % (single * 100)))
        if menqing and top_ratio >= 0.85 and top_cover >= 4:
            out.append(dict(pattern="一条龙", conf=round(min(0.6, 0.3 + 0.06 * top_cover), 2),
                            reason="门清·%s门占%.0f%%覆盖%d点" % (sn[top_s], top_ratio * 100, top_cover)))
        if menqing and edge <= 0.28 and mid >= 0.28 and n >= 6:
            out.append(dict(pattern="19", conf=round(min(0.5, 0.25 + 0.4 * (mid - 0.28)), 2),
                            reason="门清·幺九仅%.0f%%·中张%.0f%%(留幺九)" % (edge * 100, mid * 100)))
        if menqing and n >= 8 and mid >= 0.3:
            ka = sum(1 for s in range(3)
                     if seen[s * 9 + 3] >= 1 and seen[s * 9 + 5] >= 1 and seen[s * 9 + 4] <= 1)
            if ka:
                out.append(dict(pattern="卡心5", conf=0.35,
                                reason="%d门4/6已露而5未露(嵌张)" % ka))
        if out:
            players[seat] = out
    return {"juezhang": juezhang, "dead": dead, "players": players}


def _penggang_ctx_from_rec(rec, td):
    """§49.25 从 rec 直接读的碰杠上下文（不重复引擎计算）。

    只填能从识别结果确定的字段：缺门、手里还有没有缺门、补杠(from_peng)。
    牌效 far/directly_ting/拆听 需完整 game，留空由产品端决策时填。
    """
    rec = rec or {}
    hand = rec.get("hand") or []
    que_raw = rec.get("que")
    if isinstance(que_raw, dict):
        que_raw = que_raw.get("center") or que_raw.get("self")
    que = str(que_raw) if que_raw else ""
    # 手牌对子牌名
    names = []
    for t in hand:
        try:
            names.append(_rt.tile_str(int(t)) if isinstance(t, int) else str(t))
        except Exception:
            names.append(str(t))
    from collections import Counter
    cnt = Counter(names)
    pairs = [n for n, c in cnt.items() if c >= 2]
    still_need_que = bool(que) and any(q in n for n in names for q in (que,))
    # 我的副露里碰过的牌（补杠来源）
    peng_meld = set()
    for m in (rec.get("melds") or {}).values() if isinstance(rec.get("melds"), dict) else (rec.get("melds") or []):
        if not isinstance(m, (list, tuple)):
            continue
        for mm in m:
            if isinstance(mm, dict) and mm.get("type") == "peng":
                pv = mm.get("tile")
                try:
                    peng_meld.add(_rt.tile_str(int(pv)) if isinstance(pv, int) else str(pv))
                except Exception:
                    pass
    peng_ctx = {}
    for n in pairs:
        peng_ctx[n] = {"in_que": bool(que and que in n),
                       "still_need_que": still_need_que}
    gang_ctx = {}
    for n in set(pairs) | peng_meld:
        if n in peng_meld or cnt.get(n, 0) >= 4:
            gang_ctx[n] = {"kind": "bu" if n in peng_meld else "an",
                           "from_peng": n in peng_meld}
    return {"peng_ctx": peng_ctx, "gang_ctx": gang_ctx}


def _ting_candidates_from_rec(rec, max_n=8):
    """§49.27 从 rec 枚举"打一张后能听"的候选打法（建议层只读分析，不改 pick）。

    用引擎 shanten.waits 判听；遵守血战硬约束——手里还有缺门牌就不能听（假的）。
    每张候选返回 {"tile":打哪张, "waits":[听口牌名...]}，交给 ting_choice 评估。
    最多 max_n 个候选，避免刷屏；听张少/被见光的由 ting_choice 层剔除。
    """
    rec = rec or {}
    hand = rec.get("hand") or []
    counts = [0] * 27
    for t in hand:
        try:
            ti = int(t) if isinstance(t, int) else _rt.tile_from_str(str(t))
            if 0 <= ti < 27:
                counts[ti] += 1
        except Exception:
            pass
    if sum(counts) == 0:
        return []
    que_raw = rec.get("que")
    if isinstance(que_raw, dict):
        que_raw = que_raw.get("center") or que_raw.get("self")
    que_idx = {"万": 0, "筒": 1, "条": 2}.get(str(que_raw))
    try:
        sh = _mod["shanten"]
        _gg, _ = _build_game(rec)
        seen = sh.seen_counts(_gg, 0) if _gg else None
    except Exception:
        sh = _mod.get("shanten")
        seen = None
    cands = []
    if not sh:
        return cands
    for i in range(27):
        if counts[i] <= 0:
            continue
        c = counts[:]
        c[i] -= 1
        # 血战硬规则：还有缺门牌就不算真听
        if que_idx is not None and sum(c[que_idx * 9:que_idx * 9 + 9]) > 0:
            continue
        try:
            w = sh.waits(c, 0, seen=seen)
        except Exception:
            w = []
        if w:
            cands.append({"tile": _rt.tile_str(i),
                          "waits": [_rt.tile_str(t) for t, _ in w]})
            if len(cands) >= max_n:
                break
    return cands


def engine_threat_detail(rec, for_decision=False):
    """危险度明细（用户实战经验）：从牌河 + 副露 + 定缺格局反推每家对手的点炮威胁。

    §49.32 for_decision=True 时跳过 4 个"只读不改出牌"的展示模块
    (hand_infer/tile_pool/minefield/ting_progress，占单步耗时90%)。decision 三处调用
    与 lookahead 均传 True；字段保留空 dict 占位、决策字段不变，出牌结果零变化。
    §49.32b 决策路径再跳过 3 个"零消费"模块（shapes/hand_read/elimination，单帧 ~66ms，
    其中模型读牌 hand_read 独占 58ms——它们在 decision/flow/app 里引用数为 0）。
    MJ_READ_FULL=1 可强制决策路径全开（调试/对比用）。
    审计/展示/复盘调用不带此参数→仍跑完整版。


    四条判据（都只用识别层可见信息，信息边界内）：
      1) 换牌撞牌：血战开局换三张。缺一门却「早早打出非缺门、缺门牌几乎没露」
         = 换牌没撞、手里那门早清干净 = 手牌已成骨架 -> 危险度高。
         反之缺门牌连打 >=3 张 = 换牌撞了、手里还一堆缺门要慢慢清 -> 暂时安全。
      2) 碰 >=2 副：穷举真值(§26)显示碰多≠做大(做大率69.5%→57.5%)，
         而是快胡+易点炮(胡牌53.6%→71.2%、点炮37.8%→45.9%)，危险度高。
         杠则是做大信号(0杠63.9%→3+杠81.8%、暗杠80.1%)，仅记数据不改等级。
      3) 巡数：中后期才把这些信号计入「避炮打法」；早期只记录不干预出牌，
         因为早期省一炮的收益远小于错过的进张/做大牌机会（引擎实测结论）。
      4) 定缺格局位置：600局穷举标定（§24），作为全局 position 字段返回。
      5) 稀有牌型读牌（§29）：绝张=牌河硬信息(juezhang/dead)；七对/一条龙/19/卡5
         =规则提示，不改出牌，仅供综合判断与复盘。

    返回 dict：
      ok, xun, players: {seat: {que, que_cleared, que_in_river, swap_crashed,
                                 pong_n, level(0-3), tags[list], note}}
        level: 0=安全(撞牌) 1=普通 2=偏高 3=高(没撞/碰2)
      shapes: {seat: [{type, name, conf, reason}]}  搭子级结构假设（§30）
      juezhang_support: [{tile, name, waiters}]    绝张靠张已见数（§30）
      unseen: {unseen_total, hidden, hidden_19, my_waits, ukeire_zones, patterns}  未知牌池推理（§31）
      qing: {readers:[...], danger_by_tile:{...}}  清一色读牌专题（§32）
    """
    res = {"ok": False, "xun": 0, "position": None, "rare": None,
           "players": {}, "shapes": {}, "juezhang_support": [], "unseen": {},
           "qing": {}, "fast": {}, "duidui": {}, "dragon": {}, "yaojiu": {}, "qidui": {},
           "hand_read": {},  # §46 训练读牌：模型读各家手里最可能的具体牌
           "elimination": {},  # §47 时序排除读牌：从一张张出牌反推具体手牌/听牌/危险安全张
           "tile_pool": {},  # §48 精细化牌池读牌：未见池明细/断张/必有/打牌反推/还能组哪些搭子
           "hand_infer": {},  # §49 排列组合推断：枚举对手听牌暗手→自己推断他手里有什么/听什么
           "minefield": {},  # §49.13a 没断张雷区门：逐对手他最可能扣着哪门(别冲)
           "ting_progress": {},  # §49.13b 听牌进度条：逐对手离听牌多近(真值分桶)
           "big_hand": {},  # §49.14 综合大牌疑似度：逐对手 suspicion(防守开关,只防大牌)
           "own_hand": {},  # §49.15 自建基调：做大/快跑+可行性/成功率+利益危险裁决(己方)
           "fan_condition": {}, "route_switch": {},
           "ting_choice": {},  # §49.27 听口利益最大化评估
           "ting_fold": {},  # §49.28 进攻性弃听搏番(弃平胡搏大番,建议层)
           "hand_potential": {},  # §49.29 A1手牌潜力(进张/成番价值,进攻侧消费)
           "incoming_value": {},  # §49.29 A2进张价值表(每张进张番值/自摸分,决策guard按需算)
           "combo": {},  # §49.29 组合矩阵(确定性排除,防守侧消费)
           "late_game": {}}  # §49.29 后期对手细分(快速模式,防守侧消费)
    try:
        _load_engine()
        emod = _mod["tiles"]
        _g, _p = _build_game(rec)
        ph = _mod["phase"].phase_of(_g) if _g is not None else {}
        xun = int(ph.get("xun") or 1)
        res["xun"] = xun
        # 稀有牌型读牌（绝张硬信息 + 七对/龙/19/卡5规则提示，§29）
        try:
            res["rare"] = _rare_read(rec, emod)
        except Exception:
            res["rare"] = {"juezhang": [], "dead": [], "players": {}}
        # §49.32b 决策快路径跳过「零消费」展示模块（用户 2026-11-28 拍板：读了没人用的不跑）。
        # shapes / hand_read / elimination 三模块产出在 decision.py、flow/*.py、app.py 里
        # 引用数均为 0（big_hand_judge 也不依赖它们），单帧实测合计 ~66ms，其中模型读牌
        # hand_read 独占 58ms。决策路径不再白跑，字段保留空 dict/[] 占位保持结构稳定；
        # 审计/展示/复盘（for_decision=False）照旧全跑；MJ_READ_FULL=1 可强制决策路径全开。
        _read_full = (not for_decision) or os.environ.get("MJ_READ_FULL", "0") == "1"
        if _read_full:
            # 搭子级读牌（§30）：从各家牌河/副露/定缺反推手里可能的面子/搭子结构。
            # 审计 audit_shape_read.py：AUC 巡26 66.9%，top-12 命中37.8% vs 随机22.6%。
            # 只读可见信息，不读隐藏手牌；输出受约束的假设分布，不是真值。
            try:
                sr = _mod["shape_read"]
                res["shapes"] = {}
                seat_of_pid = {1: "left", 2: "top", 3: "right"}
                for pid in (1, 2, 3):
                    seat = seat_of_pid[pid]
                    pl = _g.players[pid]
                    if getattr(pl, "won", False):
                        res["shapes"][seat] = []
                        continue
                    tops = sr.read_shapes(_g, 0, pid, top_k=6)
                    res["shapes"][seat] = [
                        {"type": sh["type"], "name": sh["name"],
                         "conf": sh["conf"], "reason": sh["reason"]}
                        for sh in tops
                    ]
                # 绝张靠张：每张绝张牌听它所需的靠张在各家已见数
                res["juezhang_support"] = sr.juezhang_support(_g, 0, top_k=6)
            except Exception as e:
                res["shapes"] = {}
                res["juezhang_support"] = []
            # §46 训练读牌：模型读各家手里最可能的具体牌（监督学习，test AUC 72.9%）。
            # 独立于规则 shapes 字段，规则链路不动；无模型文件时自动降级为规则分。
            try:
                rt = _mod["read_tiles"]
                res["hand_read"] = {}
                for pid in (1, 2, 3):
                    seat = {1: "left", 2: "top", 3: "right"}[pid]
                    if getattr(_g.players[pid], "won", False):
                        res["hand_read"][seat] = []
                        continue
                    tops = rt.read_hand_model(_g, 0, pid, top_k=13, xun=xun)
                    res["hand_read"][seat] = [
                        {"tile": emod.tile_str(t), "prob": round(p, 3)} for p, t in tops
                    ]
            except Exception:
                res["hand_read"] = {}
            # §47 时序排除读牌：按出牌先后逐张排除，反推目标家手里的具体核心结构、
            # 听牌集合、我手里的危险张/安全张、我还能摸什么。只读可见信息，不改出牌主排序。
            try:
                er = _mod["elimination_read"]
                res["elimination"] = {}
                for pid in (1, 2, 3):
                    seat = {1: "left", 2: "top", 3: "right"}[pid]
                    if getattr(_g.players[pid], "won", False):
                        res["elimination"][seat] = {}
                        continue
                    er_r = er.analyze(_g, 0, pid, xun=xun)
                    _wd = er_r.get("wait_dist") or []
                    _raw0 = float(_wd[0].get("score") or 0.0) if _wd else None
                    _pc = _read_calib_prob(_raw0) if _raw0 is not None else None
                    res["elimination"][seat] = {
                        "竞争门": er_r["context"]["竞争门"],
                        "timeline": er_r["timeline"],
                        "hypotheses": er_r["hypotheses"][:5],
                        "wait_dist": er_r["wait_dist"][:6],
                        "danger": er_r["danger"][:5],
                        "safe": er_r["safe"][:6],
                        "my_draws": er_r["my_draws"],
                        "verdict": er_r["verdict"],
                        # 仅展示：整组读牌命中真胡张的校准概率，不改任何排序/出牌。
                        "read_calib": ({
                            "raw": round(_raw0, 3),
                            "p_hit": round(_pc, 3),
                            "meaning": "该组读牌命中至少一个真胡张的校准概率（上帝视角拟合，仅展示）",
                            "auc": (_read_calib_anchor().get("auc") or {}).get("frame"),
                        } if _pc is not None else {}),
                    }
            except Exception:
                res["elimination"] = {}
        if not for_decision:  # §49.32 决策快路径跳过纯展示模块
            # §48 精细化牌池读牌：未见池明细 / 断张 / 必有(鸽笼) / 他打一张牌反推手里
            # 可能有什么 + 根据已知减去的牌还能组哪些搭子。只读可见信息，不改出牌主排序。
            try:
                tpr = _mod["tile_pool_read"]
                res["tile_pool"] = {}
                for pid in (1, 2, 3):
                    seat = {1: "left", 2: "top", 3: "right"}[pid]
                    if getattr(_g.players[pid], "won", False):
                        res["tile_pool"][seat] = {}
                        continue
                    tpr_r = tpr.analyze(_g, 0, pid)
                    dr = tpr_r["discard_read"]
                    res["tile_pool"][seat] = {
                        "unknown_total": tpr_r["pool"]["unknown_total"],
                        "pool": tpr_r["pool"]["tiles"][:14],
                        "broken": tpr_r["broken"][:8],
                        "must": tpr_r["must"],
                        "discard_read": {
                            "observe": dr["observe"], "focus_suit": dr["focus_suit"],
                            "inference": dr["inference"],
                            "possible_tiles": dr["possible_tiles"][:8],
                            "shapes": dr["shapes"][:10],
                        },
                        "unclaimed": tpr_r["unclaimed"][:8],  # §48b 没要/不接=排除对子/搭+安全张
                        "patterns": tpr_r["patterns"],
                    }
            except Exception:
                res["tile_pool"] = {}
            # §49 排列组合推断器：从未见池枚举对手可能的听牌暗手(牌型分解)，用出牌约束
            # 收敛出"他手里最可能有什么/听什么/我的危险安全张"。纯可见信息，不改出牌排序。
            try:
                hi = _mod["hand_infer"]
                res["hand_infer"] = {}
                for pid in (1, 2, 3):
                    seat = {1: "left", 2: "top", 3: "right"}[pid]
                    if getattr(_g.players[pid], "won", False):
                        res["hand_infer"][seat] = {}
                        continue
                    hr = hi.analyze(_g, 0, pid, n_samples=60, seed=pid * 7 + 11)
                    res["hand_infer"][seat] = {
                        "discard": hr.get("discard"), "que": hr.get("que"),
                        "focus_suit": hr.get("focus_suit"), "n_samples": hr.get("samples"),
                        "edge_reason": hr.get("edge_reason", ""),
                        "top_hand": hr.get("top_hand", [])[:8],
                        "top_wait": hr.get("top_wait", [])[:8],
                        "danger": hr.get("danger", [])[:5],
                        "safe": hr.get("safe", [])[:6],
                    }
            except Exception:
                res["hand_infer"] = {}
            # §49.13a 没断张雷区门：某门全程没断张(牌河少/未见多/有人扣着)→逐对手画像
            # "他最可能扣哪门"，审计 66%命中真做牌门(强锁定71%)、真手扣9.2张。只读，不改出牌排序。
            try:
                mfr = _mod["minefield_read"]
                mf_r = mfr.analyze(_g, 0, xun=xun)
                res["minefield"] = {
                    "verdict": mf_r["verdict"],
                    "ranked": mf_r["ranked"],
                    "per_player": [
                        {"seat": {1: "left", 2: "top", 3: "right"}[pp["pid"]],
                         "pid": pp["pid"],
                         "top": pp["top"]}
                        for pp in mf_r.get("per_player", [])
                    ],
                    "suits": mf_r["suits"],
                }
            except Exception:
                res["minefield"] = {}
            # §49.13b 听牌进度条：逐对手离听牌多近(真值分桶基准+拆搭仅展示)。
            # 校准单调(预测10%→真18.8%、50%→72%)、AUC0.668；进度为相对刻度非绝对概率。
            try:
                tpr2 = _mod["ting_progress"]
                tpg = tpr2.analyze_all(_g, 0, xun=xun)
                res["ting_progress"] = {
                    "most_advanced": ({1: "left", 2: "top", 3: "right"}.get(tpg["most_advanced"])
                                      if tpg["most_advanced"] is not None else None),
                    "players": [
                        {"seat": {1: "left", 2: "top", 3: "right"}[p["pid"]],
                         "pid": p["pid"], "progress": p["progress"], "level": p["level"],
                         "bucket": p["bucket"], "why": p["why"], "signals": p["signals"]}
                        for p in tpg["players"]
                    ],
                }
            except Exception:
                res["ting_progress"] = {}
        # §49.14 综合大牌疑似度：清/碰/龙/七对/19/杠多/金钩钓+叠加 → 逐对手 suspicion。
        # 审计 真大胡均值0.423 vs 平胡0.231；阈值0.4命中55.5%/误判26.8%。
        # 这是防守开关的唯一入口：decision.py 的 _big_guard 读它决定"是否值得防大牌"。
        try:
            bhj = _mod["big_hand_judge"]
            bh_all = bhj.judge_all(_g, 0, xun=xun)
            res["big_hand"] = {
                "threshold": bhj.SUSPICIOUS_THRESHOLD,
                "players": [
                    {"seat": {1: "left", 2: "top", 3: "right"}[j["who"]],
                     "pid": j["who"], "suspicion": j["suspicion"], "level": j["level"],
                     "hard_signals": j["hard_signals"], "reasons": j["reasons"][:4]}
                    for j in bh_all
                ],
                "most_suspicious": (bh_all[0]["suspicion"] if bh_all else 0.0),
            }
        except Exception:
            res["big_hand"] = {}
        # §49.15 自建基调：换牌+定缺+手牌→做大/快跑基调，含做大可行性(读牌)、
        # 成功成功率、危险度、门清中张自摸收益与"利益最大化危险最小化"净效用裁决。
        # 只读建议层，不接出牌主排序。需先 _ensure_plan（own_hand 读 p.plan）。
        try:
            _ensure_plan(_p, _g, _SP())
            ohb = _mod["own_hand_baseline"]
            oh = ohb.analyze(_g, 0, xun=xun)
            res["own_hand"] = {
                "tone": oh["tone"], "tone_cn": oh["tone_cn"],
                "advice": oh["advice"], "advice_cn": oh["advice_cn"],
                "confidence": oh["confidence"], "engine_route": oh["engine_route"],
                "target": oh["target"], "target_count": oh["target_count"],
                "role": oh["role"], "demand": oh["demand"], "crash": oh["crash"],
                "sh_fast": oh["sh_fast"], "ukeire_left": oh["ukeire_left"],
                "feasibility": oh["feasibility"], "success_rate": oh["success_rate"],
                "risk": oh["risk"], "risk_parts": oh["risk_parts"],
                "all_mid": oh["all_mid"], "fast_selfdraw": oh["fast_selfdraw"],
                "selfdraw_rate": oh["selfdraw_rate"],          # §49.16 真值自摸率
                "selfdraw_multiple": oh["selfdraw_multiple"],  # 自摸/点炮倍率(未封顶6×)
                "big_selfdraw": oh["big_selfdraw"], "fast_payout": oh["fast_payout"],
                "big_payout": oh["big_payout"],
                "net_big": oh["net_big"], "net_fast": oh["net_fast"],
                "why": oh["why"],
            }
        except Exception:
            res["own_hand"] = {}
        # §49.17 番型做成条件确认（进攻侧）：从定缺入手结合全局牌局，逐番型判断
        # 还差什么关键张/未见存量/断张死路/是否满足。顶层保留清一色(兼容)，
        # all 字典放逐番型(qing/duidui/...)。只读建议层。
        try:
            _ensure_plan(_p, _g, _SP())
            fcmod = _mod["fan_condition"]
            q = fcmod.confirm_qing(_g, 0, xun=xun)
            if q.get("ok"):
                res["fan_condition"] = {
                    "pattern": q["pattern"], "chain": q["chain"],
                    "target": q["target_name"], "have": q["have"], "need": q["need"],
                    "n_want": q["n_want"], "gate_ok": q["gate_ok"],
                    "sh": q["sh"], "ukeire_kinds": q["ukeire_kinds"],
                    "key_tiles": q["key_tiles"], "unseen_pool": q["unseen_pool"],
                    "broken": q["broken"], "alive": q["alive"],
                    "status": q["status"], "jiafan": q["jiafan"],
                    "effective": q["effective"], "exclusive": q["exclusive"],
                    "baseline": q["baseline"], "baseline_cn": q["baseline_cn"],
                    "baseline_why": q["baseline_why"],
                    "why": q["why"],
                }
                res["fan_condition"]["all"] = {"qing": res["fan_condition"].copy()}
            d = fcmod.confirm_duidui(_g, 0, xun=xun)
            if d.get("ok"):
                res["fan_condition"].setdefault("all", {})["duidui"] = {
                    "pattern": d["pattern"], "chain": d["chain"],
                    "have_ke": d["have_ke"], "an_ke": d["an_ke"], "open_ke": d["open_ke"],
                    "n_pair": d["n_pair"], "potential_ke": d["potential_ke"],
                    "need_ke": d["need_ke"], "gap": d["gap"], "sh": d["sh"],
                    "key_tiles": d["key_tiles"], "broken": d["broken"],
                    "status": d["status"], "jiafan": d["jiafan"],
                    "baseline": d["baseline"], "baseline_cn": d["baseline_cn"],
                    "baseline_why": d["baseline_why"], "why": d["why"],
                }
            qd = fcmod.confirm_qidui(_g, 0, xun=xun)
            if qd.get("ok"):
                res["fan_condition"].setdefault("all", {})["qidui"] = {
                    "pattern": qd["pattern"], "chain": qd["chain"],
                    "pair_equiv": qd["pair_equiv"], "n_pair": qd["n_pair"],
                    "key_left": qd["key_left"],
                    "need": qd["need"], "gap": qd["gap"], "dead": qd["dead"],
                    "n_meld": qd["n_meld"], "sh": qd["sh"],
                    "key_tiles": qd["key_tiles"], "broken": qd["broken"],
                    "status": qd["status"],
                    "baseline": qd["baseline"], "baseline_cn": qd["baseline_cn"],
                    "baseline_why": qd["baseline_why"], "why": qd["why"],
                }
            dg = fcmod.confirm_dragon(_g, 0, xun=xun)
            if dg.get("ok"):
                res["fan_condition"].setdefault("all", {})["dragon"] = {
                    "pattern": dg["pattern"], "chain": dg["chain"],
                    "target": dg["target_name"], "kinds": dg["kinds"],
                    "gap": dg["gap"], "broken": dg["broken"], "dead": dg["dead"],
                    "key_tiles": dg["key_tiles"], "status": dg["status"],
                    "baseline": dg["baseline"], "baseline_cn": dg["baseline_cn"],
                    "baseline_why": dg["baseline_why"], "why": dg["why"],
                }
            qdui = fcmod.confirm_qingdui(_g, 0, xun=xun)
            if qdui.get("ok"):
                res["fan_condition"].setdefault("all", {})["qingdui"] = {
                    "pattern": qdui["pattern"], "chain": qdui["chain"],
                    "target": qdui["target_name"], "have": qdui["have"],
                    "need": qdui["need"], "have_ke": qdui["have_ke"],
                    "n_pair": qdui["n_pair"], "potential_ke": qdui["potential_ke"],
                    "gap": qdui["gap"], "sh": qdui["sh"],
                    "key_tiles": qdui["key_tiles"], "broken": qdui["broken"],
                    "status": qdui["status"], "jiafan": qdui["jiafan"],
                    "baseline": qdui["baseline"], "baseline_cn": qdui["baseline_cn"],
                    "baseline_why": qdui["baseline_why"], "why": qdui["why"],
                }
            yj = fcmod.confirm_yaojiu(_g, 0, xun=xun)
            if yj.get("ok"):
                res["fan_condition"].setdefault("all", {})["yaojiu"] = {
                    "pattern": yj["pattern"], "chain": yj["chain"],
                    "have_face": yj["have_face"], "jiang_ok": yj["jiang_ok"],
                    "bad_open": yj["bad_open"], "yj_types": yj["yj_types"],
                    "yj_pairs": yj["yj_pairs"], "gap": yj["gap"],
                    "key_tiles": yj["key_tiles"], "broken": yj["broken"],
                    "status": yj["status"], "dead": yj["dead"],
                    "baseline": yj["baseline"], "baseline_cn": yj["baseline_cn"],
                    "baseline_why": yj["baseline_why"], "why": yj["why"],
                }
            qc = fcmod.confirm_qidui_composite(_g, 0, xun=xun)
            if qc.get("ok"):
                res["fan_condition"].setdefault("all", {})["qidui_composite"] = {
                    "pattern": qc["pattern"], "chain": qc["chain"],
                    "pair_equiv": qc["pair_equiv"], "n_suits": qc["n_suits"],
                    "key_left": qc["key_left"],
                    "non_jiang": qc["non_jiang"], "has_root": qc["has_root"],
                    "variants": qc["variants"], "best": qc["best"],
                    "status": qc["status"], "dead": qc["dead"],
                    "key_tiles": qc["key_tiles"],
                    "baseline": qc["baseline"], "baseline_cn": qc["baseline_cn"],
                    "baseline_why": qc["baseline_why"], "why": qc["why"],
                }
            jd = fcmod.confirm_jiangdui(_g, 0, xun=xun)
            if jd.get("ok"):
                res["fan_condition"].setdefault("all", {})["jiangdui"] = {
                    "pattern": jd["pattern"], "chain": jd["chain"],
                    "have_ke": jd["have_ke"], "n_pair": jd["n_pair"],
                    "gap": jd["gap"], "n_non_jiang": jd["n_non_jiang"],
                    "jiang_pairs": jd["jiang_pairs"], "jiang_ke": jd["jiang_ke"],
                    "bad_open": jd["bad_open"],
                    "key_tiles": jd["key_tiles"], "status": jd["status"],
                    "dead": jd["dead"],
                    "baseline": jd["baseline"], "baseline_cn": jd["baseline_cn"],
                    "baseline_why": jd["baseline_why"], "why": jd["why"],
                }
            # §49.22 思路转换：消费上面已算好的 fan_condition.all + own_hand，零重复计算。
            # 只有16/32分大番(七对系)且手牌好才 drive_discard=True，其余只进建议层。
            try:
                _rs = _mod["route_switch"].evaluate(
                    res.get("fan_condition", {}).get("all", {}),
                    res.get("own_hand", {}), xun=xun)
                res["route_switch"] = {k: _rs[k] for k in
                    ("ok", "xun", "big_tier", "big_name", "big_score", "big_candidates",
                     "pair_equiv", "key_left", "dead", "hand_good", "hand_reason",
                     "abandon", "drive_discard", "switch_to", "switch_advice", "why",
                     "all", "plan", "drive_fast", "fast_reason")}  # §49.23 all/plan; §49.24 drive_fast=不利转快跑改出牌
            except Exception:
                res["route_switch"] = {}
            # §49.25 分牌型碰杠决策：消费上面已算好的建议层字段，零重复计算。
            # 只填能从 rec 直接读的上下文(in_que/打缺/补杠/拆听)；牌效 far/directly_ting
            # 需完整 game，留给产品端决策时按实际牌效填——此处缺省回退"待确认"。
            try:
                pg_ctx = _penggang_ctx_from_rec(rec, res)
                res["penggang"] = _mod["penggang_decision"].evaluate(res, rec, **pg_ctx)
            except Exception:
                res["penggang"] = {}
            # §49.26 叠加番利益最大化：消费 fan_condition.all，罗列叠加方向按
            # 番→倍→自摸3家分排序给主推。自摸率取 own_hand 的 rate 或默认0.32。
            try:
                try:
                    _zrate = float((res.get("own_hand") or {}).get("selfdraw_rate") or 0.32)
                except (TypeError, ValueError):
                    _zrate = 0.32
                _fsk = _mod["fan_stack"].evaluate(res, rec, zimo_rate=_zrate)
                res["fan_stack"] = {k: _fsk[k] for k in
                    ("ok", "roots", "menqing", "no_19", "dirs", "best", "primary",
                     "primary_fan", "why")}
            except Exception:
                res["fan_stack"] = {}
            # §49.27 听口利益最大化评估：枚举"打一张后能听"的候选，按真值胡率×
            # 喂牌质量×当前番型分数裁决。结合读对手(my_wait_viability 的被扣风险)
            # + 定缺明牌(≥2家缺=绝张会打出来)，不做无条件绝张加番。
            # 建议层只读分析，不改出牌 pick。
            try:
                _tc_cands = _ting_candidates_from_rec(rec)
                if _tc_cands:
                    # 读对手：我的每张听口牌的被扣/定缺风险 + 绝张会不会被打出来
                    _hr, _jd = {}, {}
                    try:
                        _mw = _mod["unseen_pool"].my_wait_viability(_g, 0, xun=xun)
                        for _w in (_mw.get("waits") or []):
                            _nm = _w.get("name")
                            if not _nm:
                                continue
                            _hr[_nm] = _w.get("risk", 0.0)
                            # 只在"明确被扣做牌"时传 False(读牌证据)；其余不传，
                            # 让 ting_choice 内部的必有绝张推理(紧邻全断→无靠张必打,
                            # C14: 4万6万断+5万现3剩1)/定缺兜底生效。
                            # 若这里把 unseen==1 的都塞进去，会覆盖掉断张推理误杀必喂。
                            if _w.get("unseen") == 1 and (_w.get("risk", 0) >= 0.5
                                                          and _w.get("alive_holders")):
                                _jd[_nm] = False
                    except Exception:
                        pass
                    _tck = _mod["ting_choice"].evaluate(
                        res, rec, candidates=_tc_cands,
                        holder_risk=_hr, juezhang_drop=_jd)
                    res["ting_choice"] = {k: _tck.get(k) for k in
                        ("ok", "best", "base_fan", "why", "verified")}
                    res["ting_choice"]["candidates"] = [
                        {kk: c.get(kk) for kk in ("tile", "alive", "waits", "left", "win_rate",
                                              "zimo_rate", "eff", "ev", "rank", "fan", "bei",
                                              "fan_bits", "fan_src", "bound_pattern",
                                              "jue_ok", "jue_dead", "jue_notes", "why")}
                        for c in _tck.get("candidates", [])]
                else:
                    res["ting_choice"] = {"ok": False, "reason": "当前无听牌打法"}
            except Exception:
                res["ting_choice"] = {}
            # §49.28 进攻性弃听搏番：当前已听低番口、但听口进张全在大番目标门外
            # (废门搭子弃掉零损失)、且大番骨架厚/可行/收益高 → 建议弃听搏大番。
            # 与 D-37(防守性退听求安全,已证伪)互斥。纯建议层；drive_fold 仅16/32
            # 大番+手牌极好才置位,本处不自行改 pick,交 decision 守卫(后续接)。
            try:
                _cur_waits = []
                try:
                    _cur_waits = [_w.get("name") for _w in
                                  (_mw.get("waits") or []) if _w.get("name")]
                except Exception:
                    pass
                if not _cur_waits:
                    # 回退：引擎对当前完整手牌现算听口
                    try:
                        _cnt = [0] * 27
                        for _t in (_g.players[0].hand if _g else []):
                            _ti = (_t if isinstance(_t, int)
                                   else _rt.tile_from_str(str(_t)))
                            if 0 <= _ti < 27:
                                _cnt[_ti] += 1
                        _seen0 = (_mod["shanten"].seen_counts(_g, _g.players[0])
                                  if _g else None)
                        _cw = _mod["shanten"].waits(_cnt, 0, seen=_seen0)
                        _cur_waits = [_rt.tile_str(t) for t, _ in _cw]
                    except Exception:
                        _cur_waits = []
                _tfk = _mod["ting_fold"].evaluate(res, rec, waits=_cur_waits)
                # 注意：ting_fold 各早返回分支字段不齐（未听/非低番/无骨架时只给
                # ok/fold/drive_fold/why/reasons），必须 .get 容错，否则 KeyError 被
                # 外层 except 吞成 {}，整块建议静默失效（2026-11-27 实测修复）。
                res["ting_fold"] = {k: _tfk.get(k) for k in
                    ("ok", "fold", "drive_fold", "target", "target_cn", "pattern",
                     "have", "need", "gap", "off_target_waits", "fold_discard", "why")}
                res["ting_fold"]["reasons"] = _tfk.get("reasons", [])
            except Exception:
                res["ting_fold"] = {}
        except Exception:
            res["fan_condition"] = {}
            res["route_switch"] = {}
            res["penggang"] = {}
            res["fan_stack"] = {}
            res["ting_choice"] = {}
        # §49.29 单项读牌三模块接线（2026-11-27）：
        #  · combo（组合矩阵 0.6ms）：始终算，存我对非缺门的活/残/断结论 +
        #    最可疑家的"打牌否定表"（确定性排除），供防守 guard 用。
        #  · hand_potential（A1）：只存 current_state（1~10ms）；重的 discard_options
        #    推迟到做大 guard 真正触发时按需调用，避免每步 +47ms 拖垮快路径。
        #  · late_game：这里只标 phase/xun；3秒的画像推迟到防守 guard 里用
        #    analyze_fast（单家低采样 ~50ms）按需算，不在每步决策跑。
        try:
            cr = _mod["combo_read"]
            combo_r = cr.analyze(_g, 0, 1)  # target=1 占位，否定表在 guard 按最可疑家重算
            res["combo"] = {
                "suits": combo_r.get("suits"),
                "combo": combo_r.get("combo"),
                "suit": combo_r.get("suit"),
                "my_que": combo_r.get("que"),
            }
        except Exception:
            res["combo"] = {}
        try:
            hp = _mod["hand_potential"]
            cur = hp.current_state(_g, 0)
            res["hand_potential"] = {
                "shanten": cur.get("shanten"), "tenpai": cur.get("tenpai"),
                "ukeire_summary": cur.get("ukeire_summary"),
                "que": cur.get("que"), "melds": cur.get("melds"),
            }
        except Exception:
            res["hand_potential"] = {}
        try:
            res["late_game"] = {"phase": ph.get("phase"), "xun": xun}
        except Exception:
            res["late_game"] = {}
        # 未知牌池推理（§31）：未见面=4-可见(定缺硬约束)，推出被扣张/19后期危险/
        # 我的进张死听/未知牌能组成的牌型。只读可见信息，输出受约束推断。
        try:
            res["unseen"] = _mod["unseen_pool"].full_report(_g, 0, xun=xun)
        except Exception:
            res["unseen"] = {}
        # 清一色读牌（专题 1/N，§32）：逐家读"是否做清一色"+我打哪些牌放铳。
        # 分开做——本字段只放清一色，其他牌型待各自专题验证后再加。
        try:
            res["qing"] = _mod["qing_read"].full_qing_report(_g, 0)
        except Exception:
            res["qing"] = {"ok": False, "readers": [], "danger_by_tile": {}}
        # 平胡快跑画像（专题 2/N，§33）：每家都读状态画像（做大/快跑/止损/正常），
        # 静态信号真值验证 + 动态信号真人向标注 + 一家快跑反推另一家那门牌底好。
        try:
            res["fast"] = _mod["fast_read"].full_fast_report(_g, 0, xun=xun)
        except Exception:
            res["fast"] = {"ok": False, "readers": [], "summary": {}}
        # 碰碰胡画像（专题 3/N，§34）：碰≥1主信号(真值+19pp)+跟打率(真值)
        # + 杠类信号(明/暗/补/擦杠=刻子组件，真人向，引擎策略偏差真值为负故标verified=False)。
        # 用户纠正：碰碰胡"有碰必杠、碰多补杠机会多"，已删除错误的"全碰无杠"信号。
        try:
            res["duidui"] = _mod["duidui_read"].full_duidui_report(_g, 0)
        except Exception:
            res["duidui"] = {"ok": False, "readers": [], "danger_by_tile": {}}
        # 一条龙画像（专题 4/N，§36）：定缺格局+打稀缺门+牌河覆盖骨架+
        # 碰不否决；骨架断裂(某点数未见=0)硬否决；绝张/卡心5/门清加番只标注。
        # 引擎策略不做真人一条龙打法→真局无样本，标真人向(verified=false)，非真值验证。
        try:
            res["dragon"] = _mod["dragon_read"].full_dragon_report(_g, 0)
        except Exception:
            res["dragon"] = {"ok": False, "readers": [], "danger_by_tile": {}}
        # 19画像（专题 5/N，§37）：自己打没打幺九+全场存量+我手里绝张送胡高危。
        # 引擎300局680次胡牌中全幺九0次→无真值样本，真人向(verified=false)。
        try:
            res["yaojiu"] = _mod["yaojiu_read"].full_yaojiu_report(_g, 0)
        except Exception:
            res["yaojiu"] = {"ok": False, "readers": []}
        # 七对画像（专题 6/N，§38）：全程不碰硬否决+自己牌河单张率+
        # 全场牌河反推对子候选(别人打光排除/只现1张候选/自己打过排除)。
        # 引擎无七对真值样本，真人向(verified=false)。
        try:
            res["qidui"] = _mod["qidui_read"].full_qidui_report(_g, 0)
        except Exception:
            res["qidui"] = {"ok": False, "readers": []}
        qseat = rec.get("que_by_seat") or {}
        # ---- 定缺格局位置评估（600局穷举，纯明牌，不需猜）----
        try:
            s2i = {"万": 0, "筒": 1, "条": 2}
            qs = [s2i.get(qseat.get(s)) for s in ("left", "top", "right", "center")]
            if all(q is not None for q in qs):
                from collections import Counter as _C
                cnt = _C(qs)
                mc = max(cnt.values())
                if len(cnt) == 1:
                    pat = "all_same"
                elif len(cnt) == 2 and mc == 3:
                    pat = "3v1"
                elif len(cnt) == 3:
                    pat = "2v1v1"
                else:
                    pat = "2v2"
                myq = qs[3]  # center = 我方
                # 我方角色
                if pat == "3v1":
                    common = next(s for s, n in cnt.items() if n == 3)
                    role = "blocked" if myq == common else "solo"
                elif pat == "2v1v1":
                    dup = next(s for s, n in cnt.items() if n == 2)
                    role = "dup_self" if myq == dup else "dup_out"
                elif pat == "2v2":
                    role = "even"
                else:
                    role = "dead"
                res["position"] = _position_lookup(pat, role)
        except Exception:
            pass
        river = rec.get("river_by_seat") or rec.get("river") or {}
        melds = rec.get("melds") or {}
        hu = rec.get("hu") or {}
        s2i = {"万": 0, "筒": 1, "条": 2}
        for seat in ("left", "top", "right"):
            if hu.get(seat):
                continue
            qv = qseat.get(seat)
            que_i = s2i.get(qv) if isinstance(qv, str) else None
            seq = _to_int(river.get(seat) or [])
            suits = [emod.suit_of(t) for t in seq]
            que_in_river = sum(1 for s in suits if s == que_i) if que_i is not None else 0
            # 【2026-12-01 实战纠错】"换牌撞牌"只能用【开局连续打缺】判，不能用整条牌河累计。
            # 血战定缺后，手里开局带几张缺门=换牌撞没撞；一旦打出第一张非缺门(清缺完成)，
            # 之后陆陆续续摸到缺门牌又打出，是"摸上来的"、不代表开局撞牌。旧口径把整局
            # 累计缺门张数(如缺筒整局打了5张)误判成"撞牌=前期安全"，漏掉了"持续打单一门
            # =做大"的真危险。新口径：从第一手起连续打缺的张数，遇第一张非缺门即停。
            que_open_streak = 0
            if que_i is not None:
                for s in suits:
                    if s == que_i:
                        que_open_streak += 1
                    else:
                        break
            # 与测试端一致(2026-11-29): 第一张非缺门出现即定格已打缺，后续摸到的缺不回退。
            que_cleared = (que_i is not None and
                           any(s != que_i for s in suits))
            tags = []
            level = 1
            note = ""
            # 清缺速度→牌力（probe_first_discard.py 穷举500局标定，决策链总纲§25）：
            #   首出非缺(换牌即清) 做成大牌49%/均分+4.68/点炮31% = 牌力强
            #   首出打缺(慢慢清)   做成25%/均分-0.81          = 牌力弱
            #   清缺0~1巡: 做成88~95%; 3+巡: 仅27%。清得越快越强。
            first_nonque = bool(suits and que_i is not None and suits[0] != que_i)
            clear_xun = 0
            if que_i is not None:
                qpos = [i for i, s in enumerate(suits) if s == que_i]
                clear_xun = (qpos[-1] + 1) if qpos else 0
            if first_nonque:
                tags.append("首出非缺·牌力强")
                note = (note + "；" if note else "") + "首出即非缺门(换牌清缺)，做成大牌49%，强"
                level = max(level, 2)
            # 副露计数（probe_melds.py 穷举600局标定，决策链总纲§26）
            # 关键真值：碰多≠做大！碰0→做大69.5%，碰3+→57.5%（越碰越不做大）；
            # 但胡牌率 53.6%→71.2%、点炮率 37.8%→45.9%（碰多=快胡/易点炮）。
            # 杠相反：0杠做大63.9%，2杠70.8%，3+杠81.8%；暗杠做大80.1%最强。
            # 对照审计(audit_melds.py)：副露信号对"做大识别"AUC 无增量(79.2%→79.4%)，
            # 因为做大意图在换牌定缺时就定了、副露出现太晚。故此处只记数据不改 level。
            pong_n = 0
            gang_n = 0
            an_gang = 0
            for m in (melds.get(seat) or []):
                if not isinstance(m, dict):
                    continue
                k = str(m.get("kind", "")).lower()
                typ = str(m.get("type", "")).lower()
                # 识别层送 ankong/mingkong/...，引擎送 an/ming/bu/ca，两种都要认
                is_gang = (typ == "gang" or "gang" in k or "kong" in k or "杠" in k
                           or k in ("an", "ming", "bu", "ca"))
                if is_gang:
                    gang_n += 1
                    if ("an" in k or "暗" in k or k == "an"):
                        an_gang += 1
                    continue
                pong_n += 1
            if que_cleared and que_i is not None:
                if que_open_streak <= 1 and len(suits) >= 3:
                    # 开局几乎没连打缺门就转门 -> 换牌没撞、手里早无缺门
                    level = 3; tags.append("换牌没撞·缺门已清")
                    note = "开局连打缺门仅%d张就转门，手里早无缺门，牌型已成" % que_open_streak
                elif que_open_streak >= 3:
                    # 开局连打缺门多张 -> 换牌撞了，暂时安全
                    level = 0; tags.append("换牌撞牌·缺门多")
                    note = "开局连打缺门%d张，换牌撞了(前期暂安全，后续按阶段复核)" % que_open_streak
                elif que_open_streak == 2:
                    # 连打2张: 介于撞/没撞之间，中性，不额外贴安全或危险标签。
                    note = "开局连打缺门2张后转门，撞牌不明显(整局缺门露%d张含摸上来的)" % que_in_river
            if pong_n >= 2:
                # 文案修正：穷举显示碰多其实是"快胡/点炮"倾向，不是"做大牌"倾向。
                # level 保持 3（点炮率随碰数升高属实），但不再误称碰碰胡做大。
                level = max(level, 3); tags.append("碰%d副·快胡易点炮" % pong_n)
                note = (note + "；" if note else "") + "已碰%d副，胡牌率71%%/点炮率46%%，防快胡点炮" % pong_n
            if gang_n:
                tags.append("杠%d次%s·牌力偏强" % (gang_n, "(含暗杠)" if an_gang else ""))
                note = (note + "；" if note else "") + "有%d次杠(暗杠%d)，做大牌倾向高" % (gang_n, an_gang)
            # L2 没碰=排除（课件「六万出来上家没要，暂时排除六万威胁」）：
            # 对手未缺门的牌在牌河里出现≥2张却一直没碰，说明他手里没有该门对子，
            # 该门做碰碰胡/对子听的可能下降。只作备注 tag，不改 level/决策——
            # 识别层看不到对手手牌，不能凭"没碰"就认定安全（避免误判）。
            try:
                if que_i is not None:
                    from collections import Counter
                    cnt = Counter(t for t in seq if emod.suit_of(t) != que_i)
                    unponged = [t for t, c in cnt.items() if c >= 2]
                    if unponged and pong_n == 0:
                        tags.append("未见碰·对子倾向低")
                        note = (note + "；" if note else "") + "该家非缺门牌现对却未碰，对子听倾向低"
            except Exception:
                pass
            # ===== 分阶段承上启下（MJ_THREAT_STAGE，默认开）=====
            # 前期"换牌撞牌=安全"只是起点、不是终局结论。逐级用中后期信号覆盖升级：
            #   前期(观察)：撞牌清缺 → 暂安全(level 0)，但仅是个起点；
            #   中期(中危)：清缺后非缺两门里某门占比<30%=几乎不打=留着做大 → 升 level2；
            #   后期(重危)：副露全部集中在"留的那门"=做该门清一色铁证 → 升 level3。
            # 依据：用户实战经验(145505局对家：撞牌清8万后碰杠全在条、清缺后狂打筒
            # 留条做清一色，旧逻辑只看"缺门露8张"误判偏安全)。与网上牌理口诀一致：
            # "一门不出必有大牌""碰哪门又持续退另一门=做碰的那门清一色"。
            _sname = {0: "万", 1: "筒", 2: "条"}
            stage, chain = "前期·观察", []
            if (os.environ.get("MJ_THREAT_STAGE", "1") != "0"
                    and que_i is not None and not hu.get(seat)):
                if que_cleared:
                    # 撞牌判据(第46课)：开局【连续】打缺门≥3张才算撞(2026-12-01 修正)。
                    # 不能用整条牌河累计——中后期摸上来的缺门牌打出不算撞。只露1~2张=没撞，
                    # 否则与 tag「换牌没撞·缺门已清」自相矛盾(2026-11-30 实战纠错)。
                    if que_open_streak >= 3:
                        chain.append("前期撞牌清缺")
                    else:
                        chain.append("前期清缺转门·没撞(开局连打缺门%d张)" % que_open_streak)
                    non_que = [s for s in suits if s != que_i]
                    others = [s for s in range(3) if s != que_i]
                    if len(non_que) >= 4:
                        fr = {s: sum(1 for x in non_que if x == s) / float(len(non_que))
                              for s in others}
                        kept = [s for s in others if fr[s] < 0.30]  # 几乎不打=留着做大
                        if kept:
                            ks = kept[0]
                            dropped = max(others, key=lambda s: fr[s])
                            stage = "中期·中危"
                            chain.append("中期专打%s留%s" % (_sname.get(dropped, ""), _sname.get(ks, "")))
                            level = max(level, 2)
                            tags.append("中期·留%s门做大" % _sname.get(ks, ""))
                            note = (note + "；" if note else "") + "清缺后几乎不打%s门·留着做大" % _sname.get(ks, "")
                            # 后期：副露全部集中在留门 = 做该门清一色铁证
                            meld_suits = set()
                            for mm in (melds.get(seat) or []):
                                mt = mm.get("tile", "") if isinstance(mm, dict) else str(mm)
                                for kk, si in (("万", 0), ("筒", 1), ("条", 2)):
                                    if kk in str(mt):
                                        meld_suits.add(si)
                                        break
                            if meld_suits and meld_suits == {ks}:
                                stage = "后期·重危"
                                level = 3
                                chain.append("后期副露全在%s门·清一色铁证" % _sname.get(ks, ""))
                                tags.append("后期·副露集中%s门=做清一色" % _sname.get(ks, ""))
                                note = (note + "；" if note else "") + "副露全在%s门，做%s清一色铁证·重危" % (
                                    _sname.get(ks, ""), _sname.get(ks, ""))
                        else:
                            chain.append("中期两门都出·平胡倾向")
                    else:
                        chain.append("中期牌河不足")
                else:
                    chain.append("前期打缺中·观察")
            # 危险档位与最终 level 对齐（碰2副/首出非缺可能已把 level 拉到3，
            # 此时阶段标签不该还停在"中危"，否则徽章与文字又打架）。
            tier = "观察" if level <= 1 else ("中危" if level == 2 else "重危")
            if tier == "重危" and "重危" not in stage:
                stage = stage.replace("中危", "重危").replace("观察", "重危")
            elif tier == "中危" and "中危" not in stage and "重危" not in stage:
                stage = stage.replace("观察", "中危")
            res["players"][seat] = {
                "que": qv, "que_cleared": que_cleared, "que_in_river": que_in_river,
                "que_open_streak": que_open_streak,
                "first_nonque": first_nonque, "clear_xun": clear_xun,
                "pong_n": pong_n, "gang_n": gang_n, "an_gang": an_gang,
                "level": level, "tags": tags, "note": note,
                "stage": stage, "tier": tier, "chain": "→".join(chain),
            }
        res["ok"] = True
        return res
    except Exception as e:
        print("[engine_adapter] threat_detail 异常:", e)
        return res


_TD_FRAME = {"key": None, "val": None}


def clear_threat_cache():
    """清空帧内读牌缓存。测试打桩后必须调用，否则打桩值会被上一条用例的缓存顶掉。"""
    _TD_FRAME["key"] = None
    _TD_FRAME["val"] = None


def threat_detail_cached(rec, for_decision=True):
    """帧内读牌缓存（§49.32c）：同一手牌/牌河状态只算一次。

    背景：一帧决策里 engine_threat_detail 会被调 3~4 次——read_risk_by_tile 里的
    危险度倍数、decision 主链、_hi_guard 放宽门槛、_reversal_guard 弃叫判定。
    裁剪后单次 ~20ms，这几次调用的手牌/副露/牌河/定缺完全相同，重算纯浪费。

    指纹只取「帧内不变且影响读牌结论」的字段；rec 里的 plan / 引擎缓存对象不参与，
    避免 repr 不稳定或不可序列化。只保留最近 1 个键 → 内存不涨，换帧自动失效。
    for_decision 进指纹：裁剪版比完整版少字段，两类结果绝不混用。
    任何异常退回直接调用——缓存绝不能影响正确性。
    """
    if os.environ.get("MJ_NO_TD_CACHE") == "1":   # 对照实验/排障时关掉缓存
        return engine_threat_detail(rec, for_decision=for_decision)
    try:
        key = (bool(for_decision),
               repr(rec.get("hand")), repr(rec.get("melds")),
               repr(rec.get("river")), repr(rec.get("river_by_seat")),
               str(rec.get("que")), repr(rec.get("que_by_seat")),
               str(rec.get("remaining")), repr(rec.get("hu")),
               repr(rec.get("scores")), str(rec.get("zhuang")))
    except Exception:
        return engine_threat_detail(rec, for_decision=for_decision)
    if _TD_FRAME["key"] == key and _TD_FRAME["val"] is not None:
        return _TD_FRAME["val"]
    val = engine_threat_detail(rec, for_decision=for_decision)
    _TD_FRAME["key"] = key
    _TD_FRAME["val"] = val
    return val


def engine_river_profile(rec, target_suit=None):
    """读牌河反推对手真实意图（用户实战经验落点）。

    三个信号：
      1) 打缺完成：某家牌河最后一张不是缺门 -> 已打完缺（血战规则：缺门没打完不许打别的门）。
      2) 平胡画像：打完缺后两门都打、分布均衡 -> 大概率平胡、危险度中低；
         保留「不排除七对/碰碰胡/一条龙」的可能（危险度不降到最低）。
      3) 竞争门弱点：与我目标门相同（都不缺这门=都收这门）的对手，若牌河里大量打这门
         -> 他手里这门少 -> 做这门大牌能力弱 -> 我做这门更顺（利好）。

    target_suit: 0/1/2（万/筒/条），不传则从自己手牌非缺门最多的花色推断。
    返回：ok, target_suit/name, players{seat:{...}}, summary[list], fav_delta(float)
    """
    res = {"ok": False, "target_suit": target_suit, "target_name": "",
           "players": {}, "summary": [], "fav_delta": 0.0}
    try:
        _load_engine()
        emod = _mod["tiles"]
        qseat = rec.get("que_by_seat") or {}
        # 按座位牌河：实时/快照若流量分家就用它；测试页 our_decider 会单独喂 river_by_seat
        # （测试页原 river 是四家合并到 left，仅用于碰杠可见，不能用来读各家意图）。
        river = rec.get("river_by_seat") or rec.get("river") or {}
        hu = rec.get("hu") or {}
        sname = {0: "万", 1: "筒", 2: "条"}
        s2i = {"万": 0, "筒": 1, "条": 2}
        seat_cn = {"left": "上家", "top": "对家", "right": "下家"}

        if target_suit is None:
            hand = _to_int(rec.get("hand"))
            myq = qseat.get("center") or rec.get("que")
            myq_i = s2i.get(myq) if isinstance(myq, str) else None
            cnt = [0, 0, 0]
            for t in hand:
                s = emod.suit_of(t)
                if s != myq_i:
                    cnt[s] += 1
            target_suit = max(range(3), key=lambda s: cnt[s]) if any(cnt) else None
        res["target_suit"] = target_suit
        tname = sname.get(target_suit, "")
        res["target_name"] = tname

        fav = 0.0
        summary = []
        for seat in ("left", "top", "right"):
            if hu.get(seat):
                continue
            seq = river.get(seat) or []
            tiles = _to_int(seq)
            if not tiles:
                continue
            qv = qseat.get(seat)
            que_i = s2i.get(qv) if isinstance(qv, str) else None
            suits = [emod.suit_of(t) for t in tiles]
            # 与测试端 ourbrain 保持一致(2026-11-29): 看牌河里「第一张非缺门」出现的
            # 那一刻即定格「已打缺」——第一张非缺门说明手里缺门已清，之后打出的缺门
            # 牌是刚摸到必须打的，不回退为「打缺中」。真实端牌河来自OCR、顺序天然保留。
            _first_non_que = (next((i for i, s in enumerate(suits) if s != que_i), None)
                              if que_i is not None else None)
            que_cleared = _first_non_que is not None
            que_cleared_at = (_first_non_que + 1) if _first_non_que is not None else None
            non_que = [s for s in suits if s != que_i]
            frac = {sname[s]: round(sum(1 for x in non_que if x == s) / float(len(non_que)), 2)
                    for s in range(3)} if non_que else {}
            prof, danger, note = "打缺中", "中", ""
            if que_cleared and len(non_que) >= 4:
                others = [s for s in range(3) if s != que_i]
                fr = {s: sum(1 for x in non_que if x == s) / float(len(non_que)) for s in others}
                kept = [s for s in others if fr[s] < 0.30]   # 几乎不打=留着做=危险高
                if kept:
                    prof, danger = "专做一门", "高"
                    note = "几乎不打%s门·留着做大牌" % sname[kept[0]]
                elif all(fr[s] > 0.15 for s in others):      # 两门都出=平胡倾向
                    prof, danger = "平胡画像", "中低"
                    note = "两门都出·平胡倾向（不排除七对/碰碰/龙）"
                    fav += 0.15
                    summary.append("%s打完缺两门都出·平胡倾向危险低" % seat_cn[seat])
            elif que_cleared:
                prof, danger = "牌河不足", "未知"
            weak = False
            if tname and que_i is not None and que_i != target_suit and non_que:
                tf = sum(1 for x in non_que if x == target_suit) / float(len(non_que))
                if tf >= 0.35:
                    weak = True
                    fav += 0.6
                    summary.append("%s也收%s却大量打%s·手里少，我做%s更顺"
                                   % (seat_cn[seat], tname, tname, tname))
            res["players"][seat] = {
                "que": qv, "que_cleared": que_cleared, "played_n": len(tiles),
                "que_cleared_at": que_cleared_at,  # 第几张打出第一张非缺门=打完缺定格点(与测试端一致)
                "non_que_n": len(non_que), "frac": frac, "profile": prof,
                "danger": danger, "note": note,
                "want_target": (que_i is not None and que_i != target_suit),
                "weak_in_target": weak,
            }
        res["summary"] = summary
        res["fav_delta"] = round(fav, 2)
        res["ok"] = True
        return res
    except Exception as e:
        print("[engine_adapter] river_profile 异常:", e)
        return res

def engine_lookahead(rec):
    """多步前瞻：平胡差几步 / 大牌差几步 / 值不值得搏 / 局势有利就搏、不利就跑。

    融合四路信息：当前手牌进张与向听、实测胡率表、番数→积分倍率（平胡1倍、
    清一色/碰碰胡4倍、七对8倍、龙七对/清七对16~32倍封顶），以及全局局势
    （定缺角色、分差、巡数、已胡家数、对手大牌威胁）。回答：平胡的积分期望
    vs 做大牌的积分期望，谁高就走谁；有利时放宽"差得远"的门槛，不利时提前跑。

    返回 dict（失败 ok=False，调用方回退旧逻辑）：
      ok, xun, phase, favorable, verdict, reason,
      fast  : {sh, steps_to_ting, ukeire_kinds, ukeire_left, win_rate, mult, ev}
      big   : None 或 {route, name, fan, mult, sh, steps, worth, win_rate, ev}
      chase_big  : 是否放行大牌路线
      force_fast : 局势不利/时间不够时强制回归平胡抢分
    """
    res = {"ok": False, "chase_big": False, "force_fast": False,
           "favorable": 0.0, "fast": {}, "big": None,
           "xun": 0, "phase": "", "verdict": "", "reason": ""}
    try:
        g, p = _build_game(rec)
        if g is None:
            return res
        pol = _SP()
        _ensure_plan(p, g, pol)
        shmod, fanmod, sitmod, emod = _mod["shanten"], _mod["fan"], _mod["situation"], _mod["tiles"]
        ph = _mod["phase"].phase_of(g)
        xun = int(ph.get("xun") or 1)
        res["xun"] = xun
        res["phase"] = ph.get("phase", "")
        que = p.que
        melds_n = len(p.melds or [])
        seen = shmod.seen_counts(g, p)
        demand = (getattr(g, "que_situation", {}) or {}).get("demand") or {}

        # ---- 平胡基线 ----
        fast_counts = shmod.hand_counts(p.hand, drop_suit=que)
        sh_fast = shmod.shanten(fast_counts, melds_n)
        uk_kinds, uk_left = shmod.ukeire(fast_counts, melds_n, seen, demand=demand)
        wr_fast = fanmod.win_rate(sh_fast, xun)
        if wr_fast is None:
            wr_fast = _heuristic_win_rate(sh_fast, xun)
        ev_fast = float(wr_fast) * 1          # 平胡 1 倍
        res["fast"] = {
            "sh": int(sh_fast), "steps_to_ting": max(0, int(sh_fast)),
            "ukeire_kinds": int(uk_kinds), "ukeire_left": round(float(uk_left), 1),
            "win_rate": round(float(wr_fast), 3), "mult": 1,
            "ev": round(float(ev_fast), 3),
        }

        # ---- 大牌路线：所有能做的大牌里挑积分期望最高的一条 ----
        # 七对系路线集合：七对/龙七对走"对子数"口径；清七对/清龙七对/将七对/将龙七对
        # 是复合大番(16~32倍)，难度远高于普通七对——【清七对一般不做】。
        _QIDUI_ROUTES = {"qidui", "longqidui", "qingqidui", "qinglong", "jiangqidui", "jianglong"}
        _COMPOUND_QIDUI = {"qingqidui", "qinglong", "jiangqidui", "jianglong"}
        routes = fanmod.detect(p.hand, que, melds_n, demand)
        target_suit = (getattr(p, "plan", {}) or {}).get("best_suit")
        big = None
        for route, _strength in (routes or []):
            if route == "fast" or route not in fanmod.ROUTES:
                continue
            info = fanmod.ROUTES[route]
            fan_n = int(info.get("fan", 0))
            mult = min(2 ** fan_n, 32)
            cap = int(info.get("retreat_cap", 0))
            # 七对系：用七对专用向听（对子数口径），不能套清一色的标准向听——
            # 否则"全手同门已听(标准sh=0)"会被误当成"清七对已听"，算出差0步、
            # 期望22的假大牌，面板喊做清七对、手里却拆对子，前后矛盾。
            if route in _QIDUI_ROUTES:
                sh_big = int(shmod._seven_pairs_shanten(fast_counts))
                # 复合七对(清/将七对,16~32倍)一般不做：对子不足6对(离七对听牌还差
                # 2 张以上)时降级为普通七对/龙七对，摘掉虚高的32倍帽子；
                # 七对方向本身保留（按对子数识别，用户对的方向）。
                if route in _COMPOUND_QIDUI:
                    _pairs = sum(1 for x in fast_counts if x >= 2)
                    _four = any(x >= 4 for x in fast_counts)
                    if _pairs < 6:
                        route = "longqidui" if _four else "qidui"
                        info = fanmod.ROUTES[route]
                        fan_n = int(info.get("fan", 0))
                        mult = min(2 ** fan_n, 32)
                        cap = int(info.get("retreat_cap", 0))
            # 清一色系：只按目标门（+已碰杠的同门）算向听，别的门视为废牌先打掉
            elif route.startswith("qing"):
                # 与测试端 ourbrain 保持一致(2026-11-29): 已碰杠副露是锁死的门，
                # 只要存在与目标门不同的副露，清一色物理上做不成，直接跳过该路线。
                # 否则会把异门副露当空气、算出"碰了万子却差1步清一色"的假大牌。
                has_foreign_meld = any(
                    isinstance(m.get("tile"), int) and 0 <= m["tile"] < 27
                    and emod.suit_of(m["tile"]) != target_suit
                    for m in (p.melds or [])
                )
                if has_foreign_meld:
                    continue
                cc = [0] * 27
                for t in p.hand:
                    if emod.suit_of(t) == target_suit:
                        cc[t] += 1
                for m in (p.melds or []):
                    mt = m.get("tile")
                    if isinstance(mt, int) and 0 <= mt < 27 and emod.suit_of(mt) == target_suit:
                        cc[mt] += 1
                sh_big = shmod.shanten(cc, melds_n)
            else:
                sh_big = sh_fast
            steps = int(max(0, sh_big - sh_fast))
            worth = bool(fanmod.worth(route, sh_fast, sh_big, xun)) if steps > 0 else True
            wr_big = fanmod.win_rate(sh_big, xun)
            if wr_big is None:
                wr_big = _heuristic_win_rate(sh_big, xun)
            ev_big = float(wr_big) * mult
            cand = {"route": route, "name": info.get("name", route), "fan": fan_n,
                    "mult": mult, "sh": int(sh_big), "steps": steps, "worth": worth,
                    "retreat_cap": cap, "win_rate": round(float(wr_big), 3),
                    "ev": round(float(ev_big), 3),
                    "engine_route": getattr(p, "route", None)}
            if big is None or cand["ev"] > big["ev"]:
                big = cand
        # 兜底：fan.detect 的多对子/搭子门槛比引擎 plan 严（如 5 对子待碰的
        # 碰碰胡骨架 detect 只给 fast）。引擎 plan_after_que 是训练验证过的路线，
        # 它判了 duidui/dragon/big 就说明骨架够，补进来——既尊重引擎成果，也
        # 保证「做碰碰胡」文案不丢。EV 用清缺向听 × 该路线倍率估算。
        #
        # 清一色骨架校验(2026-12-08)：引擎底层 route='big' 会误判——手牌两门各
        # 7 张、无副露时够不上清一色门槛，detect 只给 fast。若照造兜底，会把
        # 平胡向听当清一色向听(sh=sh_fast、steps=0)、算出4倍假大牌，判"值得搏"
        # 后拆掉成型的搭子/对子去清杂色(实测 r01：拆123万+1万将搏一个真4向听的
        # 清一色)。用带真实副露数的 detect 校验，骨架不够就不造这条大牌。
        # 只校验 big=清一色；碰碰胡/一条龙的兜底门槛另算，保持原样。
        eroute = getattr(p, "route", None)
        if eroute == "big":
            _fb_routes = fanmod.detect(p.hand, que, melds_n) or []
            if "qing" not in [r for r, _ in _fb_routes]:
                eroute = None   # 清一色骨架不够，跳过兜底，不造假大牌
        if big is None and eroute in ("big", "duidui", "dragon"):
            _fb_name = {"big": "清一色", "duidui": "碰碰胡", "dragon": "一条龙"}[eroute]
            _fb_fan = {"big": 2, "duidui": 2, "dragon": 2}[eroute]
            _fb_mult = 4
            _fb_wr = fanmod.win_rate(sh_fast, xun)
            if _fb_wr is None:
                _fb_wr = _heuristic_win_rate(sh_fast, xun)
            big = {"route": eroute, "name": _fb_name, "fan": _fb_fan,
                   "mult": _fb_mult, "sh": int(sh_fast), "steps": 0, "worth": True,
                   "retreat_cap": 2, "win_rate": round(float(_fb_wr), 3),
                   "ev": round(float(_fb_wr) * _fb_mult, 3),
                   "engine_route": eroute}
        res["big"] = big

        # ---- 局势有利度 ----
        role = sitmod.que_role([pl.que for pl in g.players], 0)
        fav = 0.0
        fav_parts = []
        role_score = {"solo": 1.5, "dup_out": 1.0, "even": 0.0,
                      "dup_self": -0.5, "blocked": -1.0, "dead": -0.5}
        rs = role_score.get(role, 0.0)
        fav += rs
        if rs > 0:
            fav_parts.append("定缺有利")
        elif rs < 0:
            fav_parts.append("定缺受挤")
        # §49.33 跨局分差（8局积分制）：真实牌局 scores 是按座位索引的 dict
        # {center/left/top/right: 累计分}，旧代码只认 list 导致 KeyError 被 except 吞掉、
        # "落后搏大/领先求稳"从未生效。这里 dict/list 都兼容，center/self 视为我方。
        scores = rec.get("scores")
        score_gap = None
        if isinstance(scores, dict):
            try:
                mine = float(scores.get("center", scores.get("self")))
                others = [float(scores[s]) for s in ("left", "top", "right")
                          if scores.get(s) not in (None, "")]
                if others:
                    score_gap = mine - max(others)   # 我方 - 对手最高分
            except (TypeError, ValueError):
                pass
        elif isinstance(scores, (list, tuple)) and len(scores) >= 4:
            try:
                score_gap = float(scores[0]) - max(float(x) for x in scores[1:4])
            except (TypeError, ValueError):
                pass
        if score_gap is not None:
            if score_gap < -16:
                fav += 1.5; fav_parts.append("比分落后需搏大")
            elif score_gap < 0:
                fav += 0.5; fav_parts.append("比分小落后")
            elif score_gap > 16:
                fav -= 1.0; fav_parts.append("比分领先求稳")
        # 末局风险偏好：8局制最后一局，领先则锁保守(绝不点炮送大)，落后则放宽搏大。
        # 只在 scores 可用且 round_no/total_rounds 都给出时生效，字段缺失不动。
        _rn = rec.get("round_no"); _tr = rec.get("total_rounds")
        if score_gap is not None and _rn not in (None, "") and _tr not in (None, ""):
            try:
                if int(_rn) >= int(_tr) and int(_tr) >= 2:   # 末局
                    if score_gap > 0:
                        fav -= 1.0; fav_parts.append("末局领先·锁稳不点炮")
                    elif score_gap < -8:
                        fav += 1.0; fav_parts.append("末局落后·放手搏大")
            except (TypeError, ValueError):
                pass
        if xun <= 5:
            fav += 1.0; fav_parts.append("早巡")
        elif xun >= 11:
            fav -= 1.5; fav_parts.append("晚巡时间紧")
        # 已胡家的双面性：不能一律当利空。
        # 用户实例：我和对家都要万、另两家缺万（万=我的目标门），对家提前平胡离场
        # -> 万门只剩我一人要，另两家继续打万喂我 -> 我做万清一色空间极大 = 大利好。
        # 判定：已胡对手中若有人「不缺我的目标门」(原本跟我抢这门)，他走=少竞争者；
        # 再看活着的对手里还有没有「缺这门」的(会打给我=喂牌来源)。两者都满足才是独享。
        won = int(ph.get("won") or 0)
        if won >= 1 and target_suit is not None:
            _sname = {0: "万", 1: "筒", 2: "条"}
            tgt_cn = _sname.get(target_suit, "")
            hu_map = rec.get("hu") or {}
            qseat = rec.get("que_by_seat") or {}
            _pid = {"center": 0, "self": 0, "left": 1, "top": 2, "right": 3}
            competitor_gone = 0
            feeder_alive = 0
            for seat, hv in hu_map.items():
                pid = _pid.get(seat)
                if pid in (None, 0) or not hv:
                    continue
                qv = qseat.get(seat)
                if qv and qv != tgt_cn:      # 不缺我的目标门 = 原本也想要 = 竞争者
                    competitor_gone += 1
            for seat in ("left", "top", "right"):
                if hu_map.get(seat):
                    continue
                if qseat.get(seat) == tgt_cn:  # 活着的、缺我这门的 = 喂牌来源
                    feeder_alive += 1
            # 只在还有时间做牌(早/中巡)时，"竞争者离场"才是利好；晚巡来不及做牌，
            # 一律按"时间紧"跑路，别为了让判定好看而错过抢分。
            _rem = int(rec.get("remaining") or 0)
            has_time = (_rem >= 18) if _rem > 0 else (xun <= 10)
            if competitor_gone and has_time:
                fav += 0.9 * competitor_gone
                fav_parts.append("抢同门对手已胡离场")
                if feeder_alive:
                    fav += 0.6
                    fav_parts.append("仍有%d家喂牌·独享"%feeder_alive)
                else:
                    fav_parts.append("无人喂牌·需自摸")
            else:
                fav -= 0.4 * won
                fav_parts.append("已胡%d家·时间紧"%won)
        elif won >= 1:
            fav -= 0.4 * won
            fav_parts.append("已胡%d家·时间紧"%won)
        try:
            threat, _why = engine_big_threat(rec)
        except Exception:
            threat = False
        if threat:
            fav += 0.5          # 别人做大，我平胡更跑不过 -> 更坚定搏大
            fav_parts.append("对手疑似做大")
        # 读牌河画像：打缺完成 / 平胡画像 / 竞争门弱点（对手收我目标门却大量打=手里少=利好）
        rp = engine_river_profile(rec, target_suit)
        res["river_profile"] = rp
        if rp.get("ok"):
            for _sp in (rp.get("summary") or []):
                fav_parts.append(_sp)
            _rem2 = int(rec.get("remaining") or 0)
            _time_ok = (_rem2 >= 18) if _rem2 > 0 else (xun <= 10)
            if _time_ok and rp.get("fav_delta"):
                fav += float(rp["fav_delta"])
        res["favorable"] = round(fav, 2)

        # ---- 裁决：赢积分 ----
        chase = False
        force_fast = False
        if big is None:
            verdict = "fast"
            reason_parts = ["无大牌骨架，走平胡"]
        else:
            ev_gain = big["ev"] - ev_fast
            steps = big["steps"]
            remaining = int(rec.get("remaining") or 0)
            time_ok = (remaining >= 18) if remaining > 0 else (xun <= 10)
            brave = fav >= 0.5        # 有利：差得远也搏
            weak = fav <= -0.5        # 不利：赶紧跑
            step_ok = steps <= big["retreat_cap"] + (1 if brave else 0)
            # 步数统一为"绝对向听"口径：平胡差 sh_fast 步听牌、做大差 big.sh 步听牌。
            # 文案明确写"路线向听"，与候选级 why 的"平胡·N向听(打这张后)"区分开——
            # 否则两条路线都叫"N向听"、候选也叫"平胡·N向听"，同一手三个数看着像矛盾。
            # steps = big.sh - sh_fast 是"做大比平胡路线多几步"，数字可直接横向比较。
            reason_parts = ["平胡路线%d向听(差%d步听牌)·期望%.2f" % (sh_fast, sh_fast, ev_fast),
                            "做%s路线%d向听(比平胡路线多%d步)·期望%.2f" % (big["name"], big["sh"], steps, big["ev"])]
            if weak:
                force_fast = True
                verdict = "fast"
                reason_parts.append("局势不利，弃大牌抢平胡")
            elif not time_ok and not (brave and steps <= 1):
                force_fast = True
                verdict = "fast"
                reason_parts.append("时间不够，抢平胡")
            elif sh_fast == 0:
                # 与测试端 ourbrain 保持一致(2026-11-29): 平胡已听牌时立即能胡才是
                # 王道，不再为"做XX期望更高"去搏大，交给听口层按听口宽度选最宽打法。
                chase = False
                verdict = "ting"
                reason_parts.append("已听牌，按听口宽度选最宽打法")
            elif ev_gain > 0 and step_ok and (big["worth"] or brave):
                chase = True
                verdict = "push"
                reason_parts.append("值得搏")
                if brave and steps > big["retreat_cap"]:
                    reason_parts.append("牌局有利，差得远也搏")
            else:
                verdict = "hold"
                reason_parts.append("大牌不划算，维持牌效")
        res["chase_big"] = bool(chase)
        res["force_fast"] = bool(force_fast)
        res["verdict"] = verdict
        res["reason"] = ("；".join(fav_parts) + " | " + "；".join(reason_parts)).strip(" |")
        res["ok"] = True
        return res
    except Exception as e:
        print("[engine_adapter] lookahead 异常:", e)
        return res
