# -*- coding: utf-8 -*-
"""搭子结构引擎 —— 老师"五搭牌原理"的算法化 (2026-11-20/21 早期课)。

老师原话要点:
  · "要想胡牌就必须满足五搭牌原理" —— 手牌 = 面子 + 搭子 + 将 + 孤张。
  · "当手牌搭子不理想时, 该如何高效调整, 这是至关重要的技能"。
  · 五种听牌型: 单吊 / 对倒 / 坎张 / 两面 / 多面;
    "多面听, 可胡三门及以上, 是非常理想的听牌形态, 胡牌几率相当高"
    —— 门数本身就是胡牌概率 (这是能精确算的, 不用拍)。
  · 搭子质量: 两面(2门) > 嵌张/边张(1门); 对子价值一般高于搭子。

提供:
  decompose(counts, melds_n)  -> 最优分解 (面子/搭子/将/孤张) 及搭子明细
  wait_fanout(counts13, melds_n, seen) -> (门数, 听牌型, 听口列表)
  hand_shape(counts, melds_n, que) -> 手牌搭子健康度 (几搭/缺几搭/质量)

只依赖 mjtest.engine 的 shanten (正确 tiles, 无同名冲突)。
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mjtest"))
import engine as _e

SUITS = ("万", "筒", "条")


def ti(name):
    return _e.tile_from_str(str(name))


def tn(i):
    return _e.tile_str(i)


def counts_of(hand):
    c = [0] * 27
    for t in (hand or []):
        try:
            c[ti(t)] += 1
        except Exception:
            pass
    return c


def _plan_alive(plan, seen):
    """一个分解方案里所有搭子的活张总和（seen=None 时返回0，保持旧行为）。"""
    if seen is None:
        return 0
    tot = 0
    for item in plan:
        if item[0] == "tazi":
            i, j, kind = item[1], item[2], item[3]
            if kind == "closed":
                waits = [(i + j) // 2]
            else:
                waits = [w for w in (i - 1, j + 1) if 0 <= w < 27 and w // 9 == i // 9]
            tot += sum(max(0, 4 - seen[w]) for w in waits)
        elif item[0] == "tazi_pair":
            # 对子有"碰牌双通道"(老师L1099"对子碰牌是重要进章方式")，活张权重大于搭子，
            # 让 decompose 同向听时优先保留对子，而不是把对子拆成嵌张搭+孤张。
            tot += max(0, 4 - seen[item[1]]) * 1.15
    return tot


def decompose(counts, melds_n=0, seen=None):
    """把牌拆成 面子+搭子+将+孤张, 返回分解 (老师五搭牌原理)。

    用户 2026-12-06 纠偏："搭子有牌断了或绝了可能就不是最好的了"——
    所以同向听的多种分解里，选**活张总和最大**的那个（分解也随牌局实时变化），
    而不是死取第一个。seen=None 时退回旧的"取第一个"行为。

    返回 dict: shanten, sets(含副露), partials(list[(i,j,kind)]), pair, isolated(list), alive
    partial kind: 'pair'(对子) / 'two_sided'(两面) / 'edge'(边张) / 'closed'(嵌张)
    """
    c = list(counts)
    best = {"shanten": 99, "sets": 0, "partials": 0, "pair": False,
            "plan": None, "alive": -1}

    def dfs(i, sets, partials, pair, plan):
        nonlocal best
        if sets + melds_n > 4:
            return
        if i >= 27:
            s = sets + melds_n
            p = partials
            if s + p > 4:
                p = 4 - s
            sh = 8 - 2 * s - p - (1 if pair else 0)
            alive = _plan_alive(plan, seen)
            # 向听优先；同向听时活张多的分解胜出（断章搭子自动被换掉）
            if sh < best["shanten"] or (sh == best["shanten"] and alive > best["alive"]):
                best = {"shanten": sh, "sets": s, "partials": p,
                        "pair": pair, "plan": list(plan), "alive": alive}
            return
        if c[i] <= 0:
            dfs(i + 1, sets, partials, pair, plan)
            return
        r = i % 9
        # 刻子
        if c[i] >= 3:
            c[i] -= 3; plan.append(("set", i, i, i)); dfs(i, sets + 1, partials, pair, plan)
            plan.pop(); c[i] += 3
        # 顺子
        if r <= 6 and c[i + 1] and c[i + 2]:
            c[i] -= 1; c[i + 1] -= 1; c[i + 2] -= 1
            plan.append(("set", i, i + 1, i + 2)); dfs(i, sets + 1, partials, pair, plan)
            plan.pop(); c[i] += 1; c[i + 1] += 1; c[i + 2] += 1
        # 作将
        if c[i] >= 2 and not pair:
            c[i] -= 2; plan.append(("pair", i, i, None)); dfs(i, sets, partials, True, plan)
            plan.pop(); c[i] += 2
        # 对子当搭子
        if c[i] >= 2:
            c[i] -= 2; plan.append(("tazi_pair", i, i, None)); dfs(i, sets, partials + 1, pair, plan)
            plan.pop(); c[i] += 2
        # 两面/边张搭 i,i+1
        if r <= 7 and c[i + 1]:
            kind = "two_sided" if (r >= 1 or r + 1 <= 7) and not (r == 0 or r + 1 == 8) else "edge"
            if r == 0 or (r == 6 and False):
                kind = "edge"
            c[i] -= 1; c[i + 1] -= 1
            plan.append(("tazi", i, i + 1, kind)); dfs(i, sets, partials + 1, pair, plan)
            plan.pop(); c[i] += 1; c[i + 1] += 1
        # 嵌张搭 i,i+2
        if r <= 6 and c[i + 2]:
            c[i] -= 1; c[i + 2] -= 1
            plan.append(("tazi", i, i + 2, "closed")); dfs(i, sets, partials + 1, pair, plan)
            plan.pop(); c[i] += 1; c[i + 2] += 1
        # 孤张
        c[i] -= 1; plan.append(("iso", i, None, None)); dfs(i, sets, partials, pair, plan)
        plan.pop(); c[i] += 1

    dfs(0, 0, 0, False, [])
    plan = best["plan"] or []
    partials = []
    isolated = []
    for item in plan:
        if item[0] == "tazi":
            partials.append({"tiles": [tn(item[1]), tn(item[2])], "kind": item[3],
                             "idx": [item[1], item[2]]})
        elif item[0] == "tazi_pair":
            partials.append({"tiles": [tn(item[1]), tn(item[1])], "kind": "pair",
                             "idx": [item[1], item[1]]})
        elif item[0] == "iso":
            isolated.append(tn(item[1]))
    return {"shanten": best["shanten"], "sets": best["sets"],
            "partials": partials, "partials_n": len(partials),
            "pair": best["pair"], "isolated": isolated,
            "alive": best.get("alive", 0)}


def _wait_type(counts13, waits_idx):
    """按老师五种听牌型分类: 单吊/对倒/坎张/两面/多面。"""
    n = len(waits_idx)
    if n >= 3:
        return "多面"
    if n == 0:
        return "未听"
    if n == 2:
        # 两门都是手里已有对子 -> 对倒; 否则两面/多面(两门)
        pairs_in_waits = sum(1 for w in waits_idx if counts13[w] >= 2)
        return "对倒" if pairs_in_waits >= 2 else "两面"
    # n == 1
    w = waits_idx[0]
    if counts13[w] >= 1:            # 听手里已有的单张成对 -> 单吊
        return "单吊"
    r = w % 9
    # 嵌张: 手里有 w-1 和 w+1
    if w - 1 >= 0 and w + 1 < 27 and w // 9 == (w - 1) // 9 == (w + 1) // 9:
        if counts13[w - 1] and counts13[w + 1]:
            return "坎张"
    # 边张: 12听3 / 89听7
    if r == 2 and counts13[w - 1] and counts13[w - 2]:
        return "边张"
    if r == 6 and counts13[w + 1] and counts13[w + 2]:
        return "边张"
    return "两面"  # 单门两面(另一头是绝张/现物)


def wait_fanout(counts13, melds_n=0, seen=None):
    """听牌门数 + 老师五种听牌型。门数=胡牌概率(老师: 多面听几率相当高)。

    seen: 27长已见张, 用于标记绝张听口(alive=0)。
    返回 dict: fanout(门数), live_fanout(活门数), type, waits[{idx,tile,alive}]
    """
    if _e.shanten(counts13, melds_n) != 0:
        return {"fanout": 0, "live_fanout": 0, "type": "未听", "waits": []}
    waits = []
    for i in range(27):
        if counts13[i] >= 4:
            continue
        c = list(counts13)
        c[i] += 1
        if _e.shanten(c, melds_n) == -1:
            alive = max(0, 4 - (seen[i] if seen else counts13[i]))
            waits.append({"idx": i, "tile": tn(i), "alive": alive})
    idxs = [w["idx"] for w in waits]
    return {
        "fanout": len(waits),
        "live_fanout": sum(1 for w in waits if w["alive"] > 0),
        "type": _wait_type(counts13, idxs),
        "waits": waits,
    }


def hand_shape(counts, melds_n=0, que=None):
    """手牌搭子健康度 (老师五搭牌原理): 几搭、缺几搭、搭子质量。

    老师: 胡牌=4面子+1将=五搭; 打缺后常只有四搭, 需靠摸靠张/碰对子补搭。
    返回 dict: shanten, melds, sets, partials_n, need(离五搭), quality, kinds
    """
    c = list(counts)
    if que is not None and 0 <= que < 3:
        for i in range(27):
            if i // 9 == que:
                c[i] = 0
    d = decompose(c, melds_n)
    groups = d["sets"] + d["partials_n"]   # 面子+搭子(将另算)
    need = max(0, 5 - groups - (1 if d["pair"] else 0))
    kinds = {}
    for p in d["partials"]:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    # 老师: 两面>嵌张/边张; 多对子可做碰碰/七对
    two = kinds.get("two_sided", 0)
    one = kinds.get("closed", 0) + kinds.get("edge", 0) + kinds.get("pair", 0)
    quality = round(two * 1.0 + one * 0.6 + d["sets"] * 1.2 + (0.8 if d["pair"] else 0), 2)
    return {"shanten": d["shanten"], "melds": melds_n, "sets": d["sets"],
            "partials_n": d["partials_n"], "need": need, "kinds": kinds,
            "quality": quality, "pair": d["pair"], "isolated": d["isolated"]}


# ---- 搭子质量分：老师"拆搭保好搭"逐字判据的算法化 ----
# 逐字稿 L27_44 第397-402行：
#   "两面搭子的价值是优于卡章搭子的，而卡章搭子又优于边章搭子……
#    遇到需要拆搭的情况……就应该优先保留两面搭子，转而拆掉边章搭子"
# 第389行："摸6/7万可以把卡章搭子优化成新的两面搭子"（坎张一步可升两面）。
# 因此权重：两面 > 坎张 > 边张；对子看组搭能力(3/7>5>4/6>2/8>1/9)。
GRADE_W = {"two_sided": 1.0, "closed": 0.7, "edge": 0.4, "pair": 0.55}
_PAIR_SHAPE = {3: 0, 7: 0, 5: 1, 4: 2, 6: 2, 2: 3, 8: 3, 1: 4, 9: 4}

# 老师课程表1/表2（L20_26 搭子价值课 / L27_44）：两面搭按点数位置分档，随阶段翻转。
#   序盘    23 > 34 > 45、78 > 67 > 56（靠边的 1/9 早巡容易被打出来，等它容易进张）
#   中后期  34 > 23 > 45、67 > 78 > 56（1/9 还没出来=被扣住，等它价值降）
# 键 = 两面搭较小点数(lo)：2=23,3=34,4=45,5=56,6=67,7=78；值=(序盘档, 中后期档)，档小=好。
# 这是"同档(都是两面)内"的细分系数，乘在 value 上；只在等价档内打破平局，不推翻 ukeire 主排序。
_POS_TWO = {2: (0, 1), 3: (1, 0), 4: (2, 2), 5: (2, 2), 6: (1, 0), 7: (0, 1)}
_POS_FACTOR = (1.0, 0.96, 0.92)   # 档0最好 / 档1中 / 档2差（同档内幅度，档差0.3 << 跨档差）

# 老师 L27_44"绝章绝搭"（第74-153行）：
#   绝章 = 桌面已现三张、你摸到最后一张(seen[牌]>=4=4张全明, 别人手里0张)。
#   绝搭 = 由绝章组成的搭子。价值逻辑：绝章别人碰不到/靠不上 → 配套牌(如7万配绝章8万)
#          对敌家利用性大降、容易舍出 → "只需等待自摸即可"、"听在卡章绝搭也是不错的叫口"。
#   误区(第122-125行)：见到别人碰了就跟着把绝章打掉, 是不懂绝章宝贵。
#   孤张绝章也要保留靠搭(第126-140行)。
# 关键区分：
#   搭子的【进张牌】被见满(dead waits) -> 活张0 -> 降级 (上一轮断章纠偏)。
#   搭子【自身含】绝章牌(seen>=4)      -> 配套牌易得 -> 升级 (本条绝搭)。
#   两者 seen 看的对象不同, 不冲突。
_JUE_BONUS = 1.15   # 绝搭系数：含绝章的搭子胡出率高, 同等结构下加成15%(只在等价档决胜)
_JUE_ISO_BONUS = 0.35  # 孤张绝章保留价值：第126-140行"即使孤张也保留靠搭"，小于一个活搭

# ---- 六搭拆搭口诀（老师第31课，逐字稿 L27_44 第987-1337行）----
#   六搭必须拆一搭，口诀"两对拆搭子、三对拆对子、四对看局势"：
#     · 两对拆搭子：保留两个对子的双碰通道，拆价值最低的搭子。
#     · 三对拆对子：三对必拆一对，拆最不易碰出的（中章对难碰、厚对难碰）。
#     · 四对看局势：能做七小对/碰碰胡则拆搭子留四对，否则拆对子。
#   缺门要的人数决定搭子价值（牌例二 L1161-1187）：
#     "条字两家要、筒字三家要，条字价值大于筒字，拆56筒" → 要的人越少越稀缺、价值越高。
#   对子碰出概率（牌例一 L1041-1060、牌例三 L1226-1264）：
#     边章对(1/9)易碰 > 中章对(4/5/6)难碰；牌河已现2张(厚对)更难碰。
#   以上全是乘法 tie-break 级(0.85~1.15)，只打破等价档平局，不推翻 ukeire/向听主排序。
_DEMAND_FACTOR = {0: 1.0, 1: 1.06, 2: 1.00, 3: 0.94, 4: 0.88}   # 本门几家要 → 搭子价值系数
# 对子碰出率（老师 L20_26 第22-23课"对子强弱"，序盘口径）：
#   1·9 > 2·8 > 4·6 > 对5 > 3·7
#   3·7 碰出率最低（金三银七，别家舍不得打、难碰出），与"组搭能力3·7最强"是两回事。
_PENG_RATE = {1: 1.10, 9: 1.10, 2: 1.05, 8: 1.05, 4: 0.95, 6: 0.95, 5: 0.90, 3: 0.85, 7: 0.85}
_PENG_HOU_DOWN = 0.85    # 厚对(牌河已现2张, 只剩2张可碰)更难碰
_PENG_CHANNEL = 0.5      # 六搭时对子的"碰牌通道"价值（老师L1099"对子碰牌是重要进章方式"）


def _jue_tiles(idx_list, seen):
    """搭子自身牌里, 哪些是绝章(seen>=4=4张全明, 别人手里0张)。返回索引列表。"""
    if not seen:
        return []
    return [t for t in idx_list if 0 <= t < 27 and seen[t] >= 4]


def _phase_index(seen, remaining):
    """搭子阶段：0=序盘 1=中后期 2=中期(位置口径中性)。
    与 flow/taatsu_value._phase 同口径：remaining 主判(45+/22-)，1/9 现张兜底。"""
    try:
        rem = int(remaining) if remaining not in (None, "") else None
    except (ValueError, TypeError):
        rem = None
    if rem is not None:
        if rem >= 45:
            return 0
        if rem <= 22:
            return 1
        return 2
    if seen is None:
        return 2
    yao = sum(seen[t] for t in range(27) if t % 9 in (0, 8))
    return 1 if yao >= 9 else 0


def _taizi_waits(p):
    """一个搭子还差哪几张进牌（返回 0-26 索引）。用于现场算活张。"""
    kind, idx = p["kind"], p["idx"]
    if kind == "pair":
        return [idx[0]]                      # 等碰/等对将
    lo, hi = idx[0], idx[1]
    if kind == "closed":
        return [(lo + hi) // 2]              # 13听2 / 24听3 / 79听8
    # 两面与边张：两头各一张，需同花色内
    out = []
    for w in (lo - 1, hi + 1):
        if 0 <= w < 27 and w // 9 == lo // 9:
            out.append(w)
    return out


# ---- 一上听三型（老师第32/33/34课）----
# 逐字稿 L27_44 中半（第32课七张无叫 / 第33课四人抬轿·一搭两单 / 第34课靠章）：
#   一上听(sh==1)时，手牌(含副露折算)共13张，按"已成几副"分两族：
#     · 2成牌+7张 → 第32课"七张无叫"：七张里对子数1/2/3 → 一对两搭/两对一搭/三对
#     · 3成牌+4张 → 第33/34课：两搭(四人抬轿) / 一搭两单(无将) / 一对两单(靠章)
# 课程结论：
#     · 两对一搭"既能摸牌下叫、又能碰牌下叫"双通道，效率最高(L1454)
#     · 三对"最好拆一对，保证比较多进章"(L1460) —— 拆难碰的，变两对一搭
#     · 一对两搭"只能把搭子摸成顺子才能下叫"(L1406) —— 只摸不碰，通道单一
# 对子按"张数恰好2的点数"数（课程口径），不依赖分解时对子当将还是当搭。
# 形态加成（老师第32课结论，等价档 tie-break 用，幅度 << 跨向听差，不喧宾夺主）：
#   两对一搭"既能摸牌下叫又能碰牌下叫"双通道(L1454) → 最高；
#   一对两搭"只能把搭子摸成顺子下叫"(L1406) → 单通道次之；
#   三对"最好拆一对保证进章数"(L1460) → 要拆，不加。
_ONE_AWAY_BONUS = {"两对一搭": 0.20, "一对两搭": 0.10, "三对": 0.00,
                   "四人抬轿": 0.10, "靠章": 0.10, "一搭两单": 0.00, "两对": 0.10}


def one_away_shape(counts, melds_n=0, seen=None):
    """一上听手牌形态分类（老师第32/33/34课）。不是 sh==1 的13张则返回 None。

    对子数用「将 + 搭子里的对子」数（decompose 的 pair 字段 + partials 里 kind=='pair'），
    不能用 counts 里 v==2 的点数——那张牌可能一张在成牌、一张在搭子（如 567+79 里的 7筒），
    会被误算成对子。对子无论当将还是当搭，对子总数不变，口径稳健。
    seen 必须与 shape_quality 同传，否则两者 decompose 结果不一致（对子是否保留取决于 seen）。
    """
    if sum(counts) + 3 * melds_n != 13:
        return None
    d = decompose(counts, melds_n, seen=seen)
    if d["shanten"] != 1:
        return None
    sets = d["sets"]
    pair_tazis = sum(1 for x in d["partials"] if x["kind"] == "pair")
    n_pairs = (1 if d["pair"] else 0) + pair_tazis
    partials = d["partials_n"]
    if sets == 2:
        if n_pairs == 3:
            return "三对"
        if n_pairs == 2:
            return "两对一搭"
        if n_pairs == 1:
            return "一对两搭"
        return "七张无对"
    if sets == 3:
        if n_pairs >= 2:
            return "两对"
        if n_pairs == 1:
            return "靠章"
        if partials >= 2:
            return "四人抬轿"
        if partials == 1:
            return "一搭两单"
        return "四单"
    return None


def dismantle_hint(counts, melds_n=0, seen=None):
    """六搭拆搭口诀（老师第31课）：两对拆搭子、三对拆对子、四对看局势。

    只在"组数>=6"（六搭，必须拆一组）时返回建议 dict，否则返回 None。
    组数 = 面子数 + 搭子数 + 将。对子数按 counts 里张数恰为2的点数数（课程口径）。

    返回 None 或 dict:
      groups: 组数, sets: 成牌数, n_pairs: 对子数(张数==2的点数),
      n_tazi: 搭子数(非对子搭), advice: '拆搭'/'拆对'/'看局势',
      four_pair_big: 四对时是否倾向做大(七小对/碰碰胡潜力)
    """
    d = decompose(counts, melds_n, seen=seen)
    sets = d["sets"]
    # 对子数用 decompose 的「将 + 对子搭」数（同 one_away_shape 口径），
    # 不能用 counts 里 v==2——那张牌可能一张在成牌、一张在搭子，会被误算成对。
    pair_tazis = sum(1 for x in d["partials"] if x["kind"] == "pair")
    n_pairs = (1 if d["pair"] else 0) + pair_tazis
    n_tazi = sum(1 for x in d["partials"] if x["kind"] != "pair")
    groups = sets + d["partials_n"] + (1 if d["pair"] else 0)
    if groups < 6:
        return None
    four_pair_big = False
    if n_pairs >= 4:
        # 四对看局势：牌河干净(对子基本没现)、阶段早 → 可冲七小对/碰碰胡(留四对=拆搭)
        advice = "看局势"
        if seen:
            # 四对里被牌河打残(现>=2张)的对子越少，越有做大资本
            dead_pairs = sum(1 for i in range(27) if counts[i] == 2 and seen[i] >= 2)
            four_pair_big = dead_pairs <= 1
        advice = "拆搭" if four_pair_big else "拆对"
    elif n_pairs == 3:
        advice = "拆对"
    else:
        advice = "拆搭"
    return {"groups": groups, "sets": sets, "n_pairs": n_pairs, "n_tazi": n_tazi,
            "advice": advice, "four_pair_big": four_pair_big}


def shape_quality(counts, melds_n=0, que=None, seen=None, remaining=None,
                  demand=None, dismantle=None):
    """给一手牌的搭子结构打分 —— 结合牌局现场，不是死规矩。

    分数越高 = 传入的这手牌搭子结构越好。因此"打哪张"= 使打后剩余分最高的那张。

    用户 2026-12-06 纠偏："所有前提都要结合牌局实时变化，不是死的规矩！
      比如搭子，有牌断了或者绝了那它可能就不是最好的了。"
    老师逐字稿 L27_44 第78行 "由绝章所组成的搭子就叫做绝搭"。

    算法：每个搭子的价值 = 基础档位(两面>坎张>边张) × 活张比例。
      活张 = Σ max(0, 4 - seen[进张牌])，seen = 四家牌河+副露+自己手牌。
      两面两头都断 → 价值归零（死搭），不如一个还活着的坎张。
    这样"断章/绝张"会自动把好搭子降级，决断随牌局实时变化。

    返回 {score, kinds, detail}；detail.tiles 列出每个搭子的活张，供展示证明真算。
    """
    c = list(counts)
    if que is not None and 0 <= que < 3:
        for i in range(27):
            if i // 9 == que:
                c[i] = 0
    d = decompose(c, melds_n, seen=seen)   # 同向听时按活张选最优分解（断章搭自动被换掉）
    phase = _phase_index(seen, remaining)  # 0=序盘 1=中后期 2=中期(中性)
    kinds, tile_detail = {}, []
    score = d["sets"] * 1.2 + (0.8 if d["pair"] else 0)
    for p in d["partials"]:
        k = p["kind"]
        kinds[k] = kinds.get(k, 0) + 1
        waits = _taizi_waits(p)
        alive = sum(max(0, 4 - (seen[w] if seen else 0)) for w in waits)
        full = len(waits) * 4 if waits else 4
        ratio = (alive / full) if full else 0.0
        base = GRADE_W.get(k, 0.5)
        val = base * ratio                      # 断章绝张自动降权 / 归零
        # 老师牌例二(L1161-1187)：缺门要的人数决定搭子价值——要的人越少越稀缺、价值越高。
        if demand is not None and k != "pair":
            val *= _DEMAND_FACTOR.get(demand.get(p["idx"][0] // 9, 2), 1.0)
        # 对子碰出率（老师L20_26：1·9>2·8>4·6>5>3·7）；厚对(牌河现2张)更难碰。
        if k == "pair":
            rnk = p["idx"][0] % 9 + 1
            rate = _PENG_RATE.get(rnk, 1.0)
            hou = _PENG_HOU_DOWN if (seen and seen[p["idx"][0]] >= 2) else 1.0
            val *= rate * hou
            # 六搭拆搭口诀(L987-1337)：对子碰牌是重要进章方式(L1099)，加"碰牌通道"价值。
            # 碰牌通道=碰出率×门需求×厚对×活张比例，动态决定"保对拆搭 vs 拆难碰的对"。
            # ×ratio：8万绝章(seen=4)碰不到→通道归零；厚对(seen=2)→通道减半。
            if dismantle:
                df = _DEMAND_FACTOR.get(demand.get(p["idx"][0] // 9, 2), 1.0) if demand else 1.0
                val += _PENG_CHANNEL * rate * df * hou * ratio
        pos_grade = None
        # 老师位置档：序盘 23/78 好，中后期 34/67 好。只作用于活的两面搭，断章搭已归零无需细排。
        if k == "two_sided" and phase < 2 and ratio > 0:
            lo = p["idx"][0] % 9 + 1
            pos_grade = _POS_TWO.get(lo, (2, 2))[phase]
            val *= _POS_FACTOR[pos_grade]
        # 老师绝搭：搭子自身含绝章(seen>=4) -> 配套牌敌家靠不上、易舍出 -> 胡出率高 -> 加成。
        # 只对活搭加成(死搭已归零不加, 避免"断章搭靠绝搭加成复活"的逻辑冲突)。
        jue = _jue_tiles(p["idx"], seen) if ratio > 0 else []
        jue_names = [tn(t) for t in jue]
        if jue:
            val *= _JUE_BONUS
        score += val
        # 对子组搭能力微调（老师表5：3/7 最强）
        if k == "pair":
            score -= _PAIR_SHAPE.get(p["idx"][0] % 9 + 1, 5) * 0.03 * ratio
        tile_detail.append({"tiles": p["tiles"], "kind": k,
                            "waits": [tn(w) for w in waits], "alive": alive,
                            "pos_grade": pos_grade, "jue": jue_names,
                            "value": round(val, 3)})
    phase_bonus = 0.0
    try:
        if remaining is not None and int(remaining) >= 45 and kinds.get("two_sided", 0):
            alive_two = sum(t["alive"] for t in tile_detail if t["kind"] == "two_sided")
            phase_bonus = round(0.05 * alive_two, 3)   # 序盘活的两面更值钱（按活张算）
    except (ValueError, TypeError):
        pass
    # 孤张绝章保留价值（老师第126-140行："即使孤张8万也要保留靠搭"）：
    # 绝章别人手里0张、配套牌易被舍出，靠搭潜力高于普通孤张；打掉它=丢掉这个潜力，故加分。
    jue_iso_bonus = 0.0
    jue_iso_names = []
    if seen:
        for name in d["isolated"]:
            try:
                t = ti(name)
                if seen[t] >= 4:
                    jue_iso_bonus += _JUE_ISO_BONUS
                    jue_iso_names.append(name)
            except Exception:
                pass
    # 一上听形态（老师第32/33/34课）：打完这张后若进入一上听，按形态给 tie-break 加成。
    # 只做等价档内决胜，加成幅度(0.0~0.2)远小于跨向听差，不推翻 ukeire 主排序。
    # MJ_ONE_AWAY=0 可一键回退（与 MJ_SHAPE 解耦，便于单独 AB）。
    one_away = None
    one_away_bonus = 0.0
    if d["shanten"] == 1 and os.environ.get("MJ_ONE_AWAY", "1") != "0":
        one_away = one_away_shape(c, melds_n, seen=seen)
        if one_away:
            one_away_bonus = _ONE_AWAY_BONUS.get(one_away, 0.0)
    score = round(score + phase_bonus + jue_iso_bonus + one_away_bonus, 3)
    return {"score": score, "kinds": kinds, "detail": {
        "shanten": d["shanten"], "sets": d["sets"],
        "partials": d["partials_n"], "pair": d["pair"],
        "isolated": len(d["isolated"]), "two_sided": kinds.get("two_sided", 0),
        "closed": kinds.get("closed", 0), "edge": kinds.get("edge", 0),
        "phase": phase, "phase_bonus": phase_bonus,
        "jue_iso": jue_iso_names, "jue_iso_bonus": round(jue_iso_bonus, 3),
        "one_away": one_away, "one_away_bonus": round(one_away_bonus, 3),
        "tiles": tile_detail}}


if __name__ == "__main__":
    cases = {
        "单吊": ["1万", "2万", "3万", "4万", "5万", "6万", "7万", "8万", "9万", "1条", "2条", "3条", "5条"],
        "两面": ["1万", "2万", "3万", "4万", "5万", "6万", "7万", "8万", "9万", "1条", "1条", "4条", "5条"],
        "对倒": ["1万", "1万", "2万", "2万", "4万", "5万", "6万", "7万", "8万", "9万", "1条", "2条", "3条"],
        "坎张": ["1万", "2万", "3万", "4万", "5万", "6万", "7万", "8万", "9万", "1条", "2条", "4条", "5条"],
        "边张": ["1万", "2万", "3万", "4万", "5万", "6万", "7万", "8万", "9万", "1条", "2条", "8条", "9条"],
    }
    for name, h in cases.items():
        c = counts_of(h)
        f = wait_fanout(c)
        hs = hand_shape(c)
        print("%-4s 向听%d → [%s] 门数%d 活门%d | 搭子%d 缺%d搭 质量%.1f %s" %
              (name, hs["shanten"], f["type"], f["fanout"], f["live_fanout"],
               hs["partials_n"], hs["need"], hs["quality"], hs["kinds"]))
