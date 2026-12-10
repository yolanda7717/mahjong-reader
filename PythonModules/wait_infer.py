# -*- coding: utf-8 -*-
"""对手听牌精确推断 (wait inference) —— 回应用户 2026-12-06 的核心追问：

  "桌面现了那么多，出现的牌有些绝了，有些一张没见，
   他要听牌只有那几种组合，为什么会算不出来？"

用户的洞察是对的：不需要枚举对手的手牌（C(n,13) 天文数字），
而是枚举**和牌形**（4面子1将的结构）——这是有限的，且被明牌约束大幅剪枝：
  - 已见 4 张的牌 = 绝张，对手不可能有 → 从牌池剔除
  - 对手缺门 = 手里无该门 → 整门剔除
  - 对手碰/杠掉的牌 = 明牌，从可用池扣减
全满两门 66 万种 → 真实牌局几万种 → 后期几千种，0.1 秒内算完。

输出：给定全场明牌，推断"对手可能听哪几种牌"及每种的确定性证据（多少种胡牌形含它）。
放铳判断因此可以基于"我打这张，落在对手 X% 的可能胡牌形里"——现场数出来，不是拍的。

信息边界：只用明牌（四家牌河/副露/定缺 + 自己手牌）。绝不读对手暗牌。
牌编码：0-8万 9-17筒 18-26条。
"""
from functools import lru_cache
from collections import Counter

SUITS = ("万", "筒", "条")
_BASE = {"万": 0, "筒": 9, "条": 18}


def ti(name):
    s = str(name).strip()
    return _BASE[s[1]] + int(s[0]) - 1


def tn(i):
    return "%d%s" % (i % 9 + 1, SUITS[i // 9])


# ---------------------------------------------------------------------------
# 和牌形枚举：给定每种牌的可用上限，枚举所有 面子+将 的合法组合。
# 用 lru_cache 缓存，同一 (牌池,面子数,将数) 只算一次。
# ---------------------------------------------------------------------------
@lru_cache(maxsize=200000)
def _decomp(avail_t, need_sets, need_pair):
    """avail_t: 27 长，每种牌最多可用张数。返回 frozenset[27长counts]。"""
    avail = list(avail_t)
    out = set()
    F = [0] * 27

    def rec(i, rem, sets_left, pair_left):
        if sets_left == 0 and pair_left == 0:
            out.add(tuple(F))
            return
        if i >= 27:
            return
        c = rem[i]
        max_seq = 0
        if i % 9 <= 6 and i + 2 < 27:
            max_seq = min(c, rem[i + 1], rem[i + 2], sets_left)
        for kk in range(0, min(c // 3, sets_left) + 1):
            for pp in range(0, min(c // 2, pair_left) + 1):
                left_after = c - 3 * kk - 2 * pp
                for ss in range(0, min(max_seq, left_after, sets_left - kk) + 1):
                    delta = [0] * 27
                    delta[i] = 3 * kk + 2 * pp + ss
                    if ss:
                        delta[i + 1] += ss
                        delta[i + 2] += ss
                    for j in (i, i + 1, i + 2):
                        if j < 27:
                            F[j] += delta[j]
                    rec(i + 1, rem, sets_left - kk - ss, pair_left - pp)
                    for j in (i, i + 1, i + 2):
                        if j < 27:
                            F[j] -= delta[j]

    rec(0, avail, need_sets, need_pair)
    return frozenset(out)


def _visible_counts(rec):
    """全场已见张数（含我手牌 + 四家牌河 + 四家副露）。"""
    seen = [0] * 27

    def add(tiles, n=1):
        for t in tiles:
            if 0 <= t < 27:
                seen[t] += n

    add([ti(x) for x in (rec.get("hand") or []) if str(x).strip() and str(x).strip()[0:1] in "123456789"])
    melds = rec.get("melds") or {}
    for seat in ["self", "left", "top", "right"]:
        for m in (melds.get(seat) or []):
            tile = m.get("tile") if isinstance(m, dict) else (tn(m[0]) if isinstance(m, (list, tuple)) else None)
            if tile:
                try:
                    add([ti(tile)], 4 if ("kong" in str(m.get("kind", "")) or "杠" in str(m.get("kind", ""))) else 3)
                except Exception:
                    add([ti(tile)], 3)
    river = rec.get("river") or {}
    for seat in ("left", "top", "right", "center"):
        add([ti(x) for x in (river.get(seat) or []) if str(x).strip() and str(x).strip()[0:1] in "123456789"])
    return seen


def _seat_avail(seen, que_idx, melds_n, seat_melds, qing_suit=None):
    """某对手的可用牌池：4-已见，剔除缺门，再扣掉他副露占用的张数。

    qing_suit（清一色门约束）：读牌判定该对手在冲某门清一色时传入，
    其胡牌形只能落在该门（清一色 = 4面子1将全同一门），其余门（含非缺门的
    另一门）的牌对他无胡牌意义 → 从牌池剔除。这样枚举出的 waits 就是
    "清一色对手真正听什么"，不被万/筒稀释。
    """
    avail = [max(0, 4 - seen[i]) for i in range(27)]
    if que_idx is not None and 0 <= que_idx < 3:
        for i in range(27):
            if i // 9 == que_idx:
                avail[i] = 0
    if qing_suit is not None and 0 <= qing_suit < 3:
        for i in range(27):
            if i // 9 != qing_suit:
                avail[i] = 0
    # 副露里的牌已被他从牌池拿走，剩余可见但不在暗手——已在 seen 里扣过，这里不重复
    return avail, 4 - melds_n  # 还需凑的面子数


def _river_signal(rec, seat):
    """对手牌河读牌（按时序加权）——用户 2026-12-06 的关键修正：

      "早上(早期)打的他在往听牌上靠，真正要看的是中后期他打出来的牌。"

    早期他还在做牌、打孤张废张，那些牌不代表最终不要；接近听牌时打出的牌才
    暴露真实意图。所以：
      - 每张舍牌按时序加权：越靠后权重越高（早期弱、中后期强）
      - 中后期现物（后半段亲手打过）才严格归零；早期现物只轻度衰减
      - 弃门/无靠张统计只用中后期加权值

    返回 (强现物idx集, 弱现物idx集, 加权舍牌数[3], 中后期无靠张[3])。
    """
    river = (rec.get("river") or {}).get(seat) or []
    n = len(river)
    strong_gb, weak_gb = set(), set()
    disc_w = [0.0, 0.0, 0.0]
    late_tiles = []
    for k, x in enumerate(river):
        s = str(x).strip()
        if not (s and s[0:1] in "123456789" and len(s) >= 2 and s[1] in "万筒条"):
            continue
        try:
            idx = ti(s)
        except Exception:
            continue
        pos = k / float(max(1, n - 1))       # 0(最早) ~ 1(最近)
        w = 0.15 + 0.85 * (pos ** 2)          # 早期弱信号，中后期强信号
        if pos >= 0.5:
            strong_gb.add(idx)               # 后半段现物 → 严格归零
            late_tiles.append(idx)
        else:
            weak_gb.add(idx)                 # 前半段现物 → 弱信号
            if idx in strong_gb:
                weak_gb.discard(idx)         # 打过两次且后半段也有 → 算强
        disc_w[idx // 9] += w
    # 无靠张：只看中后期打的牌，彼此不相邻=在清这门
    no_partner = [0.0, 0.0, 0.0]
    for si in range(3):
        st = [t % 9 for t in late_tiles if t // 9 == si]
        if len(st) >= 2:
            linked = sum(1 for a in st for b in st if 0 < abs(a - b) <= 2)
            no_partner[si] = round(1.0 - min(1.0, linked / (len(st) * 2.0)), 2)
    return strong_gb, weak_gb, disc_w, no_partner


def infer_seat(rec, seat="right", cap=400000, qing_suit=None):
    """推断单个对手可能听什么。

    qing_suit: 该对手读牌判定在冲的清一色门(0万/1筒/2条)。传入时把其牌池
    约束在该门再枚举——清一色对手的听口只能落在该门。

    返回 dict:
      ok, seat, que, shapes_n, waits[{tile,idx,forms,pct,alive}], top_waits,
      dead_tiles(绝张), n_unknown
    """
    seen = _visible_counts(rec)
    qb = rec.get("que_by_seat") or {}
    q = qb.get(seat) if isinstance(qb, dict) else None
    que_idx = None
    if q and str(q)[0] in SUITS:
        que_idx = SUITS.index(str(q)[0])
    melds = (rec.get("melds") or {}).get(seat) or []
    melds_n = len(melds)
    avail, need_sets = _seat_avail(seen, que_idx, melds_n, melds, qing_suit=qing_suit)
    if need_sets < 0:
        need_sets = 0

    # 自适应阈值（诚实边界）：可用牌 ≤ 40 张时精确枚举才划算（实测 ~0.3s/3万形）；
    # 早期牌河短、可用牌 > 40 时组合爆炸（50+张=3.5s，且候选本就几十万种没区分度），
    # 此时如实降级为"未精确枚举"，由启发式读牌接管。用户的场景正是后期少牌，恰好命中。
    n_avail = sum(avail)
    if n_avail > 40:
        strong_gb, weak_gb, disc_w, no_partner = _river_signal(rec, seat)
        by_suit = {}
        for si, sname in enumerate(SUITS):
            by_suit[sname] = {"kinds": 0, "coverage": 0, "read_coverage": 0,
                              "tiles": [], "is_que": (si == que_idx),
                              "discarded": round(disc_w[si], 1), "no_partner": no_partner[si],
                              "decay": 1.0}
        return {
            "ok": True, "seat": seat,
            "que": SUITS[que_idx] if que_idx is not None else None,
            "exact": False, "reason": "可用牌%d张>40,早期候选过多改用读牌启发式" % n_avail,
            "shapes_n": 0, "calc_ms": 0, "waits": [], "top_waits": [],
            "dead_n": sum(1 for a in avail if a == 0), "n_unknown": n_avail,
            "by_suit": by_suit,
            "river": {"genbutsu": [tn(i) for i in sorted(strong_gb)],
                      "early_genbutsu": [tn(i) for i in sorted(weak_gb - strong_gb)],
                      "disc_by_suit": {SUITS[i]: round(disc_w[i], 1) for i in range(3)}},
        }

    t0 = __import__("time").time()
    shapes = _decomp(tuple(avail), need_sets, 1)  # 标准胡：面子+1将
    # 七对（无副露时）
    seven = set()
    if melds_n == 0:
        seven = _decomp(tuple(avail), 0, 7)
    all_shapes = shapes | seven
    dt = __import__("time").time() - t0

    total = len(all_shapes)
    cnt = Counter()
    for F in all_shapes:
        for i in range(27):
            if F[i] >= 1:
                cnt[i] += 1

    # === 读牌修正层：叠加对手牌河（按时序：早期弱、中后期强）===
    strong_gb, weak_gb, disc_w, no_partner = _river_signal(rec, seat)
    # 门级衰减：中后期打得越多、越无靠张 → 该门听牌可能性越低（有下界，留余地）
    max_disc = max(disc_w) if max(disc_w) > 0 else 1
    suit_decay = []
    for si in range(3):
        disc_ratio = disc_w[si] / float(max_disc)          # 0~1，这场他最弃的门=1
        decay = 1.0 - 0.55 * disc_ratio * (0.6 + 0.4 * no_partner[si])
        suit_decay.append(max(0.3, decay))

    waits = []
    for i, c in sorted(cnt.items(), key=lambda x: -x[1]):
        raw = round(c * 100.0 / total, 1) if total else 0
        su = i // 9
        if i in strong_gb:
            # 中后期现物：他接近听牌时亲手打过 → 几乎不可能胡，归零
            adjusted = 0.0
            gb_kind = "strong"
        elif i in weak_gb:
            # 早期现物：他还在往听牌靠，打的可能是孤张 → 只轻度衰减，不归零
            adjusted = round(raw * 0.7 * suit_decay[su], 1)
            gb_kind = "early"
        else:
            adjusted = round(raw * suit_decay[su], 1)
            gb_kind = None
        waits.append({
            "tile": tn(i), "idx": i, "forms": c,
            "pct": raw,                             # 纯和牌形覆盖度（未读牌）
            "read_pct": adjusted,                   # 叠加牌河读牌后的可能性
            "genbutsu": gb_kind is not None,        # 是否打过（前端兼容）
            "gb_kind": gb_kind,                     # strong=中后期现物 / early=早期现物
            "suit_decay": round(suit_decay[su], 2),
            "alive": avail[i],
        })
    # 排序改用读牌后的可能性
    waits.sort(key=lambda w: -w["read_pct"])
    dead = [tn(i) for i in range(27) if avail[i] == 0]
    # 按门分组统计：明确告诉用户"缺哪门→那门0种，其余每门各几种"。
    # 用户 2026-12-06 质疑"缺万可以听条和筒啊，为什么只算一个"——
    # 其实是展示只截了 top5 全是筒，算法两门都算了。这里显式按门摊开。
    by_suit = {}
    for si, sname in enumerate(SUITS):
        group = [w for w in waits if w["idx"] // 9 == si]
        by_suit[sname] = {
            "kinds": len(group),
            "coverage": round(sum(w["pct"] for w in group), 1),
            "read_coverage": round(sum(w["read_pct"] for w in group), 1),
            "tiles": [{"tile": w["tile"], "pct": w["pct"],
                       "read_pct": w["read_pct"], "genbutsu": w["genbutsu"],
                       "gb_kind": w.get("gb_kind")} for w in group],
            "is_que": (si == que_idx),
            "discarded": round(disc_w[si], 1),    # 加权舍牌数（中后期权重高）
            "no_partner": no_partner[si],        # 中后期无靠张程度
            "decay": round(suit_decay[si], 2),
        }
    return {
        "ok": True, "seat": seat, "exact": True,
        "que": SUITS[que_idx] if que_idx is not None else None,
        "shapes_n": total, "calc_ms": round(dt * 1000),
        "waits": waits, "top_waits": waits[:8], "dead_n": len(dead),
        "by_suit": by_suit,
        "river": {"genbutsu": [tn(i) for i in sorted(strong_gb)],
                  "early_genbutsu": [tn(i) for i in sorted(weak_gb - strong_gb)],
                  "disc_by_suit": {SUITS[i]: round(disc_w[i], 1) for i in range(3)}},
        "n_unknown": sum(avail),
    }


def infer_all(rec, cap=400000, qing_by_seat=None):
    """推断三家对手，返回汇总。

    qing_by_seat: {seat: suit(0/1/2)}，读牌判定某家在冲某门清一色时传入，
    让该家的听口枚举约束在该门内。
    """
    qb = qing_by_seat or {}
    out = {"ok": True, "seats": {}, "my_hand": list(rec.get("hand") or [])}
    for s in ("left", "top", "right"):
        out["seats"][s] = infer_seat(rec, s, cap=cap, qing_suit=qb.get(s))
    # 全局最危险待牌：三家读牌后可能性之和（含现物/舍牌修正）
    agg = Counter()
    for s in ("left", "top", "right"):
        for w in out["seats"][s]["waits"]:
            agg[w["idx"]] += w.get("read_pct", w["pct"])
    out["danger_ranking"] = [
        {"tile": tn(i), "idx": i, "score": round(v, 1)}
        for i, v in sorted(agg.items(), key=lambda x: -x[1])[:12]
    ]
    return out


if __name__ == "__main__":
    # d06 争议牌局：三家都缺条，看对手能听什么
    rec = {
        "hand": ["9万", "9万", "8万", "5万", "2筒", "7筒", "7筒", "3万"],
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "que_by_seat": {"left": "条", "top": "条", "right": "条"},
        "river": {
            "left": ["9条", "2条", "8条", "5条", "7条"],
            "top": ["1条", "9条", "9条"],
            "right": ["3万", "3筒", "8万", "4筒", "3筒", "1条", "6万"],
        },
    }
    r = infer_all(rec)
    for s in ("left", "top", "right"):
        d = r["seats"][s]
        print("%s 缺%s 和牌形%d(%.0fms) 能听%d种 绝张%d张" %
              (s, d["que"], d["shapes_n"], d["calc_ms"], len(d["waits"]), d["dead_n"]))
        print("  最可能:", [(w["tile"], str(w["pct"]) + "%") for w in d["top_waits"][:6]])
    print("全局最危险:", [(x["tile"], x["score"]) for x in r["danger_ranking"][:8]])
