# -*- coding: utf-8 -*-
"""
四川血战麻将 · 算番 / 危险度 / 终局结算内核
============================================
牌编码(与 engine.py 一致): 0-26
  0-8  万(m) 1-9 ; 9-17 筒(p) 1-9 ; 18-26 条(s) 1-9
  四川麻将无字牌, 共 27 种, 每种 4 张, 合计 108 张。

补齐 engine.py(向听/进张) 缺失的三块:
  1) score()        算番(微乐表)
  2) danger_level() 危险度: 基于对手定缺+牌河+副露, 估算某张牌点炮风险等级(血战阶段防守)
  3) settle_endgame() 终局: 查花猪 / 查大叫 / 退税闭环

🔴 2026-11-22 修正说明v5(权威口径): 平胡=0番=×1倍, 每+1番翻倍, 封顶5番=×32。
  基础番型(取最高一项, 不重复): 平胡0 / 对对胡2 / 清一色2 / 七对2 / 全幺九3
                                / 清对4 / 将对3 / 龙七对3 / 将七对4 / 清七对4
                                / 清龙七对5 / 一条龙2
  加番(每项 +1 番, 可累加): 卡心5 / 金钩钓 / 门清 / 中张 / 自摸 / 杠上花 / 杠上炮 / 抢杠
                           / 海底捞月 / 绝张, 天胡+3 / 地胡+2
                           / 根(每四张同牌, 明杠暗杠补杠与手里四张都算, 七对路线减一根)
  注: 「过手」是漏胡规则(能否胡), 不算番; 将对/将七对天然无1/9会再吃中张+1(正常, 封顶32)。
  封顶 5 番; 倍数 = 2^番(平胡 0 番 = ×1, 封顶 5 番 = ×32)
  结算: 点炮 = 放炮那一家独付 底分 × 2^番(全额, 不减半, 其余两家不付胡牌分)
        自摸 = 三家各付 底分 × 2^番(番数已含"自摸加底"+1)
  注: 清幺九/幺九将对在此表归入「带幺九」/「清对」同一番数, 不单列(与 estimateFan 一致)。
"""
from functools import lru_cache

SUIT_NAMES = ["万", "筒", "条"]

# ---------------- 基础工具 ----------------
def suit_of(t: int) -> int:
    return t // 9

def is_terminal(t: int) -> bool:
    r = t % 9
    return r == 0 or r == 8

def is_258(t: int) -> bool:
    return (t % 9) in (1, 4, 7)

def tile_str(t: int) -> str:
    return f"{t % 9 + 1}{SUIT_NAMES[t // 9]}"

def hand_to_counts(tiles) -> list:
    c = [0] * 27
    for t in tiles:
        c[t] += 1
    return c

def tile_from_str(s: str) -> int:
    s = s.strip()
    for i, name in enumerate(SUIT_NAMES):
        if name in s:
            return (int(s.split(name)[0]) - 1) + i * 9
    letter = s[-1].lower()
    if letter in ("m", "p", "s"):
        return (int(s[:-1]) - 1) + ("mps".index(letter)) * 9
    raise ValueError(f"无法解析牌: {s}")

def parse_tiles(text: str) -> list:
    import re
    out = []
    for m in re.finditer(r"(\d+)([mps])", text):
        suit = "mps".index(m.group(2))
        out += [(int(ch) - 1) + suit * 9 for ch in m.group(1)]
    for m in re.finditer(r"(\d+)([万筒条])", text):
        suit = SUIT_NAMES.index(m.group(2))
        out += [(int(ch) - 1) + suit * 9 for ch in m.group(1)]
    return out

# ---------------- 和牌分解 ----------------
def _decompose(counts, need_sets):
    """在 counts[27] 中分解出 need_sets 个面子(刻子或顺子)。
    返回 list of bool: 每个元素表示该分解是否“全刻子(无顺子)”。空表=无法分解。
    注意: 不用缓存——递归原地修改 counts, 缓存会串味。"""
    def rec(idx, remaining):
        if remaining == 0:
            return [True] if all(counts[i] == 0 for i in range(idx, 27)) else []
        if idx >= 27:
            return []
        if counts[idx] == 0:
            return rec(idx + 1, remaining)
        out_l = []
        i = idx
        r = i % 9
        # 刻子
        if counts[i] >= 3:
            counts[i] -= 3
            for v in rec(i, remaining - 1):
                out_l.append(v)
            counts[i] += 3
        # 顺子
        if r <= 6 and i + 2 < 27 and counts[i + 1] > 0 and counts[i + 2] > 0:
            counts[i] -= 1; counts[i + 1] -= 1; counts[i + 2] -= 1
            for _ in rec(i, remaining - 1):
                out_l.append(False)  # 出现顺子 -> 非全刻子
            counts[i] += 1; counts[i + 1] += 1; counts[i + 2] += 1
        return out_l

    return rec(0, need_sets)

def _normal_decomps(counts_concealed, need_sets):
    """返回 (存在分解, 是否可全刻子)。need_sets = 4 - 副露数。
    必须遍历所有将牌候选, 取“是否存在全刻子分解”, 不能遇到首个可分解将牌就停。"""
    found_any = False
    found_all_trip = False
    for i in range(27):
        if counts_concealed[i] >= 2:
            counts_concealed[i] -= 2
            subs = _decompose(counts_concealed, need_sets)
            counts_concealed[i] += 2
            if subs:
                found_any = True
                if any(subs):
                    found_all_trip = True
    return found_any, found_all_trip

# ---------------- 带幺九 / 清幺九 专用分解 ----------------
# 全带幺九: 每副牌(含将)都必须含幺九(1/9)。允许的面子只有:
#   刻子 111 / 999(各花色) ; 顺子 123 / 789(各花色)。将只能是 11 / 99。
def _decompose_yao(counts, need_sets):
    """用“含幺九的面子”分解 need_sets 个面子, 不可剩牌。返回是否成功。"""
    def rec(idx, remaining):
        if remaining == 0:
            return all(counts[i] == 0 for i in range(idx, 27))
        if idx >= 27:
            return False
        if counts[idx] == 0:
            return rec(idx + 1, remaining)
        i = idx
        r = i % 9
        # 111 / 999 刻子
        if (r == 0 or r == 8) and counts[i] >= 3:
            counts[i] -= 3
            if rec(i, remaining - 1):
                counts[i] += 3
                return True
            counts[i] += 3
        # 123 顺子
        if r == 0 and i + 2 < 27 and counts[i + 1] > 0 and counts[i + 2] > 0:
            counts[i] -= 1; counts[i + 1] -= 1; counts[i + 2] -= 1
            if rec(i, remaining - 1):
                counts[i] += 1; counts[i + 1] += 1; counts[i + 2] += 1
                return True
            counts[i] += 1; counts[i + 1] += 1; counts[i + 2] += 1
        # 789 顺子
        if r == 6 and i + 2 < 27 and counts[i + 1] > 0 and counts[i + 2] > 0:
            counts[i] -= 1; counts[i + 1] -= 1; counts[i + 2] -= 1
            if rec(i, remaining - 1):
                counts[i] += 1; counts[i + 1] += 1; counts[i + 2] += 1
                return True
            counts[i] += 1; counts[i + 1] += 1; counts[i + 2] += 1
        return False
    return rec(0, need_sets)

def _is_daiyao9(counts_concealed, need_sets):
    """是否全带幺九(每副牌含幺九, 将为11/99)。"""
    pair_cands = [i for i in (0, 8, 9, 17, 18, 26) if counts_concealed[i] >= 2]
    for p in pair_cands:
        counts_concealed[p] -= 2
        ok = _decompose_yao(counts_concealed, need_sets)
        counts_concealed[p] += 2
        if ok:
            return True
    return False

# ---------------- 夹五(卡二条/夹心五) ----------------
def _is_jiawu(tiles, melds, win_tile):
    """夹五: 胡的是「五」(rank5), 听「4+6」嵌张。
    判定(对齐 mjsim.js _isJiaWu): 赢牌 rank=5 + 去掉赢牌后暗牌含同花色4和6,
    且去掉4、6各一张后剩余 = (3-副露数)面子+1对。副露也能夹五。"""
    if win_tile is None:
        return False
    try:
        win_tile = int(win_tile)
    except Exception:
        return False
    if not (0 <= win_tile < 27) or win_tile % 9 + 1 != 5:
        return False
    h13 = list(tiles)
    if win_tile not in h13:
        return False
    h13.remove(win_tile)
    c = hand_to_counts(h13)
    four, six = win_tile - 1, win_tile + 1
    if not (0 <= four < 27 and 0 <= six < 27):
        return False
    if c[four] < 1 or c[six] < 1:
        return False
    c[four] -= 1
    c[six] -= 1
    need = 3 - len(melds)          # 去掉4、6后暗牌还需凑 (3-副露数) 面子 + 1 对
    if need < 0:
        return False
    for i in range(27):
        if c[i] >= 2:
            c[i] -= 2
            ok = bool(_decompose(c, need))
            c[i] += 2
            if ok:
                return True
    return False

# ---------------- 算番 ----------------
def score(tiles, melds=None, que=None, self_draw=False,
          ganghua=False, gangpao=False, qianggang=False, haidi=False,
          juezhang=False, guoshou=False, tianhu=False, dihu=False,
          win_tile=None, jingou=False, cap_fan=5):
    """计算一手胡牌的番数/倍数/牌型名。

    参数:
      tiles      : 胡牌时手牌编号列表(含自摸/点炮那张, 共 14 - 副露占用), 不含已亮明副露
      melds      : 已亮明副露 list of {tiles:[...], kind:'pong'|'kong'}; 每个算 1 固定面子
      que        : 定缺花色 0/1/2, 胡牌含该花色即花猪
      self_draw  : 自摸(加番)
      ganghua   : 杠上花(加番)
      gangpao   : 杠上炮(加番)
      jingou    : 金钩钓(全杠单钓, 加番)
      cap_fan   : 番数封顶(默认 5 番)
    返回 dict: {huapig, error, fan, fan_capped, mult, name, breakdown[]}
    """
    # 🔴 2026-11-18 官方权威表(平胡0番=1倍, 番数=log2(官方倍数)), 逐项移植 mjsim.js estimateFan。
    melds = melds or []
    # 🔴 修正说明v5 B4: 接口允许 hand 不含胡牌那张(四碰单吊时 hand 只有 1 张), 用 winTile 补齐
    if win_tile is not None:
        try:
            _wt = int(win_tile)
        except Exception:
            _wt = None
        if _wt is not None and 0 <= _wt < 27:
            _fixed_used = sum(4 if m["kind"] in ("kong", "ankong", "mingkong", "bugang", "gang") else 3 for m in melds)
            if len(tiles) + _fixed_used < 14:
                tiles = list(tiles) + [_wt]
    counts_concealed = hand_to_counts(tiles)
    # 副露按真实张数展开(杠=4张) —— 根/断幺九/一条龙都要看全部牌
    all_tiles = list(tiles)
    for m in melds:
        n = 4 if m["kind"] in ("kong", "ankong", "mingkong", "bugang", "gang") else 3
        all_tiles += [m["tiles"][0]] * n
    total_counts = hand_to_counts(all_tiles)
    fixed = len(melds)
    need_sets = 4 - fixed

    # 花猪: 三门花色都在; 或含定缺花色
    suits_present = {suit_of(t) for t in all_tiles}
    if len(suits_present) == 3:
        return _ret(True, "花猪(三门)", counts_concealed, breakdown=["手牌含三种花色→花猪"])
    if que is not None and any(suit_of(t) == que for t in all_tiles):
        return _ret(True, "花猪(含缺门)", counts_concealed,
                    breakdown=[f"胡牌仍含定缺花色{SUIT_NAMES[que]}→花猪"])

    single_suit = len(suits_present) == 1
    roots = sum(1 for c in total_counts if c == 4)   # 根数(含副露杠)

    # 七对结构
    qd = (fixed == 0 and sum(counts_concealed) == 14 and
          sum(counts_concealed[t] // 2 for t in range(27)) == 7 and
          all(counts_concealed[t] in (0, 2, 4) for t in range(27)))

    # 普通型分解(对对胡/金钩钓用)
    found_any, found_all_trip = _normal_decomps(counts_concealed[:], need_sets)
    if not qd and not found_any:
        return _ret(False, "非和牌型", counts_concealed, error="无法分解为4面子+将")
    melds_all_trip = all(m["kind"] in ("pong", "kong", "ankong", "mingkong", "bugang") for m in melds)
    all_pong = (not qd) and found_all_trip and melds_all_trip

    # 带幺九: 暗牌每面子含1/9 且副露刻子也是1/9
    melds_yao = all(is_terminal(t) for m in melds for t in m["tiles"])
    daiyao = (not qd) and _is_daiyao9(counts_concealed[:], need_sets) and melds_yao

    # 一条龙: 某门 1-9 齐全(含副露)
    has_dragon = any(all(total_counts[s * 9 + r] >= 1 for r in range(9)) for s in range(3))

    # 金钩钓: 四组刻子/杠全部明出 + 手里只剩一对将(单吊) —— 加番+1番(修正说明v5)
    # 约束(B1): 必须 melds 数量=4 且手牌只剩将, 否则普通对对胡(零副露/一副碰)会被误判成金钩钓
    jin_gou = (fixed == 4 and all_pong and sum(counts_concealed) == 2)

    jia_wu = _is_jiawu(tiles, melds, win_tile)

    # ---- 基础番型(取最高一项) ----
    # 判定顺序(修正说明v5): 七对系(将七对>清龙七对>清七对>龙七对>七对)
    #          > 全幺九 > 一条龙 > 将对 > 清对 > 清一色 > 对对胡 > 平胡
    # 金钩钓改为「加番+1」(四组明刻/杠+单吊将), 不再是独立基础番型
    all_258 = all((t % 9 + 1) in (2, 5, 8) for t in all_tiles)
    if qd:
        if all_258:
            base, name = 4, "将七对"
        elif roots > 0 and single_suit:
            base, name = 5, "清龙七对"
        elif single_suit:
            base, name = 4, "清七对"
        elif roots > 0:
            base, name = 3, "龙七对"
        else:
            base, name = 2, "七对"
    elif daiyao:
        base, name = 3, "全幺九"
    elif has_dragon:
        base, name = 2, "一条龙"
    elif all_pong and all_258:
        base, name = 3, "将对"
    elif all_pong and single_suit:
        base, name = 4, "清对"   # 用户口径2026-12-09: 清对=4番16倍(放铳16/自摸每家32)
    elif single_suit:
        base, name = 2, "清一色"
    elif all_pong:
        base, name = 2, "对对胡"
    else:
        base, name = 0, "平胡"

    # ---- 加番(各+1, 可累加) ----
    bk = [name]
    add = 0
    if jia_wu:
        add += 1; bk.append("卡心5+1")
    # 金钩钓: 四组明刻/杠 + 单吊将 -> +1番(修正说明v5)
    if jin_gou:
        add += 1; bk.append("金钩钓+1")
    # 门清: 没碰/明杠/补杠(暗杠ankong不算破门清); 七对必然门清, 也照加(修正说明v5)
    menqing = all(m["kind"] in ("ankong",) for m in melds)
    if menqing:
        add += 1; bk.append("门清+1")
    # 中张(旧称"断幺九"): 全手无1、9
    has_yao = any((i % 9 + 1) in (1, 9) and total_counts[i] > 0 for i in range(27))
    if not has_yao:
        add += 1; bk.append("中张+1")
    if self_draw:
        add += 1; bk.append("自摸+1")
    if ganghua:
        add += 1; bk.append("杠上花+1")
    if gangpao:
        add += 1; bk.append("杠上炮+1")
    if qianggang:
        add += 1; bk.append("抢杠+1")
    if haidi:
        add += 1; bk.append("海底捞月+1")
    if juezhang:
        add += 1; bk.append("绝张+1")
    # 🔴 修正说明v5: 「过手」是漏胡规则(能否胡), 与番数无关, 从算番彻底移除
    if tianhu:
        add += 3; bk.append("天胡+3")
    if dihu:
        add += 2; bk.append("地胡+2")
    # 根: 每根+1; 七对路线(龙七对/清龙七对)基础番已含一根, 减1
    root_fan = roots
    if qd and root_fan > 0:
        root_fan -= 1
    if root_fan > 0:
        add += root_fan; bk.append(f"根×{root_fan}+{root_fan}")

    fan = base + add
    capped = min(fan, cap_fan)
    mult = 2 ** capped
    return {"huapig": False, "error": None, "fan": fan, "fan_capped": capped,
            "mult": mult, "name": name, "breakdown": bk, "counts": counts_concealed}

def _finish(base, root_fan, name, self_draw, ganghua, gangpao, cap_fan, counts,
            qianggang=False, haidi=False, juezhang=False, menqing=False, duanyao=False,
            breakdown=None):
    """统一加番(各+1, 可累加): 自摸/杠上花/杠上炮/抢杠胡/海底捞月/绝张/门清/中张, 另加根(每根+1)。
    🔴 2026-10-28 用户裁决(全模块唯一口径):
       ① 根必须加番 —— 四张一样的牌(明杠/暗杠/补杠/手里四张未杠都算)每个 +1 番
       ② 平胡按 1 番起算(不是 0 番)
       ③ 点炮不减半 —— 放炮那一家付 2^番, 其余两家不付胡牌分
       金钩钓: 官方血战到底无此项 → 已删除(参数 jingou 保留仅为向后兼容)。"""
    add = 0
    bk = list(breakdown or [name])
    if self_draw:
        add += 1; bk.append("自摸+1")
    if ganghua:
        add += 1; bk.append("杠上花+1")
    if gangpao:
        add += 1; bk.append("杠上炮+1")
    if qianggang:
        add += 1; bk.append("抢杠+1")
    if haidi:
        add += 1; bk.append("海底捞月+1")
    if juezhang:
        add += 1; bk.append("绝张+1")
    if menqing:
        add += 1; bk.append("门清+1")
    if duanyao:
        add += 1; bk.append("中张+1")
    if root_fan:
        add += root_fan; bk.append(f"根×{root_fan}+{root_fan}")
    fan = base + add
    capped = min(fan, cap_fan)
    mult = 2 ** capped  # 统一: 倍数 = 2^番(平胡1番=×2, 封顶5番=×32)
    return {"huapig": False, "error": None, "fan": fan, "fan_capped": capped,
            "mult": mult, "name": name, "breakdown": bk, "counts": counts}

def _ret(huapig, name, counts, error=None, breakdown=None):
    return {"huapig": huapig, "error": error, "fan": 0, "fan_capped": 0,
            "mult": 0, "name": name, "breakdown": breakdown or [], "counts": counts}

# ---------------- 终局结算(查叫/查花猪/退税) ----------------
def settle_endgame(players):
    """血战到底流局/收尾结算分类。

    players: list of dict { name, hand(编号), que, hu(已胡), ting(听牌) }
    返回 {huapig:[], not_ting:[], ting:[]} —— 具体赔付由调用方按番数计算。
    """
    res = {"huapig": [], "not_ting": [], "ting": []}
    for p in players:
        hand = p.get("hand", [])
        suits = {suit_of(t) for t in hand}
        has_que = p.get("que") is not None and any(suit_of(t) == p["que"] for t in hand)
        if p.get("hu"):
            res["ting"].append(p["name"]); continue
        if len(suits) == 3 or has_que:
            res["huapig"].append(p["name"]); continue
        (res["ting"] if p.get("ting") else res["not_ting"]).append(p["name"])
    return res

def _expand_counts(counts):
    out = []
    for t, c in enumerate(counts):
        out += [int(t)] * int(c)
    return out

def melds_to_scoring(melds):
    """把花样繁多的副露输入统一成 score() 需要的 [{'tiles':[...], 'kind':'pong'|'kong'}]。

    兼容三种输入:
      (tile, kind) 元组      —— app.py /api/recommend 用这种
      {'tile':x,'kind':...}  —— 部分前端用这种
      {'tiles':[...],'kind'} —— score() 原生格式
    """
    out = []
    for m in (melds or []):
        kind = None
        if isinstance(m, dict):
            kind = str(m.get("kind", "pong"))
            tiles = m.get("tiles")
            if tiles:
                out.append({"tiles": [int(t) for t in tiles], "kind": kind})
                continue
            tile = m.get("tile")
            if tile is None:
                continue
        else:
            tile = m[0]
            kind = str(m[1]) if len(m) > 1 else "pong"
        n = 4 if ("kong" in kind or "gang" in kind or "杠" in kind) else 3
        out.append({"tiles": [int(tile)] * n, "kind": "kong" if "kong" in kind else "pong"})
    return out

# ---------------- 杠（刮风下雨）即时结算 ----------------
# 规则口径（research_learnings.md 2.2，已与用户确认）:
#   直杠(别人打出第4张)   -> 点杠者单独付 2×底注
#   补杠/面下杠(碰后摸第4张) -> 未胡各家各付 1×底注
#   暗杠(手中四张)        -> 未胡各家各付 2×底注
#   杠上炮 = 呼叫转移: 杠牌所得转付给胡牌者
#   抢杠胡: 仅"补杠"(碰后摸到第4张、把碰加成杠)可被抢杠胡; 刮风下雨即时收的杠钱作废退回
#           "直杠"(别人打出第4张直接杠) 和 "暗杠"(手中四张自杠) 均不可抢, 即时生效
GANG_KINDS = {"mingkong": "直杠", "ankong": "暗杠", "bugang": "补杠"}

def settle_gang(kind, gang_seat, from_seat, alive_seats, base=1):
    """一次杠的即时收款。返回转账明细 [{from,to,amount,reason}...]。

    kind       : 'mingkong'(直杠) | 'bugang'(补杠/面下杠) | 'ankong'(暗杠)
    from_seat  : 直杠时的点杠者seat（其余为 None）
    alive_seats: 当前未出局(未胡)的座位列表, 不含杠牌者自己
    """
    mult = {"mingkong": 2, "bugang": 1, "ankong": 2}.get(kind, 1)
    items = []
    kname = GANG_KINDS.get(kind, kind)
    payers = [] if kind == "mingkong" else list(alive_seats)
    if kind == "mingkong":
        if from_seat is not None:
            payers = [from_seat]
    for p in payers:
        if p == gang_seat:
            continue
        items.append({"from": p, "to": gang_seat, "amount": mult * base,
                      "reason": f"{kname}收钱"})
    return items

# ---------------- 胡牌结算（含一炮多响 / 呼叫转移） ----------------
def settle_win(winners, from_seat, mults, base=1, self_draw=False,
               alive_seats=None, gang_proceeds=None):
    """一次胡牌的结算（支持一炮多响 + 杠上炮呼叫转移）。

    winners      : 赢家 seat 列表（多个 = 一炮多响）
    from_seat    : 点炮者 seat（自摸时填 None）
    mults        : {winner_seat: 倍数 2^番}
    alive_seats  : 自摸时仍在局内的座位（含赢家）；点炮时可省略
    gang_proceeds: [(付费seat, 金额)] —— 杠上炮时杠牌所得转付给赢家（呼叫转移）
    """
    items = []
    for w in winners:
        m = int(mults.get(w, 1))
        amt = m * base
        if self_draw:
            for p in (alive_seats or []):
                if p == w:
                    continue
                items.append({"from": p, "to": w, "amount": amt,
                              "reason": f"自摸赔付{m}倍"})
        else:
            if from_seat is not None and from_seat != w:
                items.append({"from": from_seat, "to": w, "amount": amt,
                              "reason": f"点炮赔付{m}倍"})
    # 杠上炮 = 呼叫转移：杠牌所得转付给每个赢家
    for (payer, amt) in (gang_proceeds or []):
        for w in winners:
            items.append({"from": payer, "to": w, "amount": int(amt),
                          "reason": "杠上炮呼叫转移"})
    return items

# ---------------- 终局：查花猪 / 查大叫 / 退税 ----------------
HUAPIG_MULT = 16          # 花猪赔付封顶倍数（常见 16 倍 / 48 分）

def settle_round(players, base=1, huapig_mult=HUAPIG_MULT, do_refund=True):
    """血战到底终局完整结算 —— 查花猪 / 查大叫 / 退税。

    players: list of dict
      name        : 显示名
      seat        : 座位号
      hand        : 手牌牌号列表（含已亮明副露外的暗牌）
      melds       : [{'tiles':[...], 'kind':'pong'|'kong'}]
      que         : 定缺花色 0/1/2 或 None
      hu          : 是否已胡
      ting        : 是否听牌
      hu_mult     : 最大可能倍数(听牌者用于查大叫赔付, 由 eval_waits 的 max_mult 得到)
      gangs       : 已收的刮风下雨 [{'kind':..., 'from':seat|None, 'amount':int,
                                     'payers':[(seat,amount)]}] 用于退税
    返回 dict:
      {items:[{from,to,amount,reason}], totals:{seat:净分}, huapig:[name], not_ting:[name],
       ting:[name], note:[提示]}
    🔴 2026-11-22 修正说明v5 方案A: 终局只查叫(查大叫+退税), 花猪仅标记不罚钱——
      花猪真出现说明流程被打断, 是 bug, 不该罚玩家。
    """
    def all_tiles(p):
        ts = list(p.get("hand") or [])
        for m in (p.get("melds") or []):
            ts += list(m.get("tiles") or [])
        return ts

    huapig = []  # 检测到的花猪名单（仅标记, 不罚钱 —— 方案A）
    groups = {"not_ting": [], "ting": []}
    for p in players:
        ts = all_tiles(p)
        suits = {suit_of(t) for t in ts}
        que = p.get("que")
        has_que = que is not None and any(suit_of(t) == que for t in ts)
        # 三门 == 含缺门（缺门未打完必然三门）, 两者等价
        is_huapig = (len(suits) >= 3 or has_que) and not p.get("hu")
        if is_huapig:
            huapig.append(p.get("name"))
        if p.get("ting") or p.get("hu"):
            groups["ting"].append(p)
        else:
            # 花猪手里必有缺门牌 -> 必未听牌, 按未听牌参与查大叫
            groups["not_ting"].append(p)

    items = []
    totals = {p["seat"]: 0 for p in players}
    note = []

    if huapig:
        note.append("检测到花猪(" + "、".join(huapig) + ")：按方案A不罚钱（流程被打断属bug），仅按未听牌查大叫")

    # ① 查大叫：未听牌者（含花猪）赔每个听牌者其"最大可能番"
    for payer in groups["not_ting"]:
        for recv in groups["ting"]:
            if recv.get("hu"):
                continue                     # 已胡者已单独结算, 不再收查大叫
            m = int(recv.get("hu_mult") or 1)
            amt = m * base
            if amt <= 0:
                continue
            items.append({"from": payer["seat"], "to": recv["seat"], "amount": amt,
                          "reason": f"查大叫:{payer.get('name')}赔{recv.get('name')}{m}倍"})

    # ② 退税：流局且未听牌 -> 原路退回全部刮风下雨所得
    if do_refund:
        for p in players:
            ting_or_hu = p.get("ting") or p.get("hu")
            for g in (p.get("gangs") or []):
                if ting_or_hu:
                    continue                 # 仅未听牌者退税
                for (payer_seat, amt) in (g.get("payers") or []):
                    items.append({"from": p["seat"], "to": payer_seat, "amount": int(amt),
                                  "reason": f"退税:{p.get('name')}未听牌退回杠钱"})

    for it in items:
        totals[it["from"]] = totals.get(it["from"], 0) - it["amount"]
        totals[it["to"]] = totals.get(it["to"], 0) + it["amount"]

    if not groups["not_ting"]:
        note.append("全部听牌 -> 无查大叫赔付")
    if any(p.get("hu_mult") in (None, 0) for p in groups["ting"] if not p.get("hu")):
        note.append("有听牌者未提供 hu_mult(最大番), 查大叫按 1 倍估算")

    return {"items": items, "totals": totals,
            "huapig": huapig,
            "not_ting": [p.get("name") for p in groups["not_ting"]],
            "ting": [p.get("name") for p in groups["ting"]],
            "note": note}

if __name__ == "__main__":
    def t(name, tiles, **kw):
        r = score(tiles, **kw)
        print(f"{name:14s} -> {r['name']:6s} 番={r['fan']} 封顶={r['fan_capped']} 倍={r['mult']}  {r['breakdown']}")
    t("平胡", parse_tiles("123456789m123p55p"))
    t("对对胡", parse_tiles("333555888m222p55p"))
    t("清一色", parse_tiles("123456789m123m99m"))
    t("七对", parse_tiles("112233445566m77p"))
    t("龙七对", parse_tiles("111122334455m66p"))
    t("清七对", parse_tiles("11223344556677p"))
    t("清龙七对", parse_tiles("11112233445566p"))
    t("清对", parse_tiles("222333444555m66m"))
    t("带幺九", parse_tiles("123789m123789p99m"))
    t("清幺九", parse_tiles("123789789789m11m"))
    t("平胡自摸", parse_tiles("123456789m123p55p"), self_draw=True)
    t("清一色+根+自摸+杠花(封顶5)", parse_tiles("123456789m123m11m"), self_draw=True, ganghua=True)
    t("花猪(三门)", parse_tiles("123m123p123s11m"))
