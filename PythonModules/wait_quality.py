# -*- coding: utf-8 -*-
"""叫口真实胡牌率 —— 老师"叫口好坏标准"第④方面的算法化 (L27_44 2402-2477)。

老师原话（逐字）：
  "第四个方面就是判断 要胡的牌敌家手上有没有，摸到了会不会打，这就涉及到算牌和猜牌了。
   比如有敌家在牌局中后期打出了生章2万，那大概率他手上有一对2万，而且极有可能是123万……
   这也就意味着2万断章了……不要以为他打了2万手上就没有了。"
  牌例结论："反观2万，而且已经现了两张，敌家在拆搭的时候一般会选择拆掉边章和熟章，
   这就让我们的胡牌有了更大的机会。所以这里打掉8万去胡2万是比较合理的。"

翻成算法：一个叫口牌 t 好不好，不只看"余几张"，还要看这张牌在全场的流通状态：
  1. 断章度：我手 + 四家副露 + 四家牌河 已见几张（真值，非猜测）；被碰/杠=3/4张直接锁死。
     老师："2万断章了" = 已见张数逼近4。
  2. 生章晚现：某家在牌局中后期才打出这张（生张），老师判"他手里还有对/搭"→
     这张牌别人还捏着，作为我的叫口更难胡（喂不出来）。
     反之早期现/熟张多 = 流通好，容易胡（老师："2万已现两张、是熟章→胡它机会大"）。
  3. 已见越少、越早现 → 流通越好 → 叫口质量越高。

这些全是明牌真值（牌河顺序 + 副露 + 自己手牌），不读暗牌。老师说的"他手里有对2万"
我们不硬猜具体对子，而是用"中后期生张未流通"这个可观测事实折算成流通折损。

回退：MJ_WAITQUAL=0 关闭，退回原 _wait_effective（只用定缺必喂/死叫）。
"""
import os

from tiles import tile_from_str


def _enable():
    return os.environ.get("MJ_WAITQUAL", "1") != "0"


def seen_and_timing(rec, counts, melds_list):
    """算每张牌的 (已见张数, 是否晚现生张, 被碰杠锁死数)。全明牌真值。"""
    seen = [0] * 27
    for t, n in enumerate(counts or []):
        seen[t] += n
    # 我方副露
    for m in (melds_list or []):
        try:
            ti = tile_from_str(str(m.get("tile", "")))
            k = str(m.get("kind", ""))
            seen[ti] += 4 if ("gang" in k or "杠" in k) else 3
        except Exception:
            pass
    # 对手副露（碰3/杠4，直接锁死流通）
    locked = [0] * 27
    opp_melds = (rec.get("opp_melds") or {}) if rec else {}
    if not opp_melds:
        all_m = (rec.get("melds") or {}) if rec else {}
        opp_melds = {s: ms for s, ms in all_m.items() if s not in ("self", "center")}
    for ms in (opp_melds.values() if isinstance(opp_melds, dict) else []):
        for m in (ms or []):
            try:
                tile = m.get("tile") if isinstance(m, dict) else (m[0] if isinstance(m, (list, tuple)) else None)
                if tile is None:
                    continue
                ti = tile_from_str(str(tile))
                k = str(m.get("kind", "")) if isinstance(m, dict) else ""
                n = 4 if ("gang" in k or "杠" in k) else 3
                seen[ti] += n
                locked[ti] += n
            except Exception:
                pass
    # 四家牌河：按打出顺序，判断是否中后期才现（生张晚现）
    late_seen = [0] * 27
    river = (rec.get("river") or {}) if rec else {}
    for seq in river.values():
        n = len(seq or [])
        half = n / 2.0
        for k, name in enumerate(seq or []):
            try:
                ti = tile_from_str(str(name))
                seen[ti] += 1
                if n >= 4 and k >= half:      # 中后期才打出
                    late_seen[ti] += 1
            except Exception:
                pass
    return seen, late_seen, locked


def flow_score(t, seen, late_seen, locked):
    """叫口牌 t 的流通分 ∈ [0,1]：越高越容易胡到（老师：熟张/早现/未被碰杠）。

    老师的两条真值合成：
      · 断章：已见越多越难胡。left = 4 - seen[t]（可胡余张）；left=0 → 0。
        再考虑 late：中后期才现的生张，别人捏着概率高 → 折损。
      · 碰杠锁死：locked[t]>=3 基本绝张 → 接近0。
    """
    left = max(0, 4 - seen[t])
    if left <= 0:
        return 0.0
    base = left / 4.0                       # 余张占比 0.25/0.5/0.75/1.0
    # 中后期晚现生张：老师"他手里还有对/搭，不会打" → 流通折损
    late = late_seen[t]
    late_pen = 1.0 - min(0.5, 0.2 * late)   # 晚现1张-20%,2张-40%,封顶-50%
    # 碰杠锁死：这张被碰/杠走大半 → 几乎无法成为我的叫口
    lock_pen = 0.15 if locked[t] >= 3 else 1.0
    return round(max(0.0, base * late_pen * lock_pen), 3)


def rank_waits(waits_idx, rec, counts, melds_list):
    """给一组听口按老师的流通分排序。返回 [(idx, flow)] 降序。

    waits_idx: 听口牌索引列表。用于"同样是听，别人更容易喂哪张"的决胜。
    """
    if not _enable() or not waits_idx:
        return [(i, None) for i in waits_idx]
    seen, late, locked = seen_and_timing(rec, counts, melds_list)
    out = [(i, flow_score(i, seen, late, locked)) for i in waits_idx]
    out.sort(key=lambda x: -x[1])
    return out


def analyze_waits(hand, que, opp_melds=None, river=None, melds_list=None):
    """老师"叫口好坏"展示：枚举打每张后的听口，给每张叫口算真实流通分。

    返回 dict: options[{drop, waits:[{tile, left, late, locked, flow}], avg_flow}],
              detail{seen,late,locked}
    """
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mjtest"))
    import engine as eng
    counts = [0] * 27
    for t in (hand or []):
        try:
            counts[eng.tile_from_str(str(t))] += 1
        except Exception:
            pass
    q = None
    if que is not None:
        q = que if isinstance(que, int) else {"万": 0, "筒": 1, "条": 2}.get(str(que)[:1])
    rec = {"opp_melds": opp_melds or {}, "river": river or {}}
    seen, late, locked = seen_and_timing(rec, counts, melds_list or [])
    options = []
    for d in sorted(set(hand or [])):
        try:
            di = eng.tile_from_str(str(d))
        except Exception:
            continue
        cc = counts[:]
        cc[di] -= 1
        if eng.shanten(cc, 0, q) != 0:
            continue
        waits = []
        for i in range(27):
            if q is not None and i // 9 == q:
                continue
            if cc[i] >= 4:
                continue
            c2 = cc[:]
            c2[i] += 1
            if eng.shanten(c2, 0, q) == -1:
                left = max(0, 4 - seen[i])
                fl = flow_score(i, seen, late, locked)
                waits.append({"tile": eng.tile_str(i), "idx": i, "left": left,
                              "late": late[i], "locked": locked[i], "flow": fl})
        if not waits:
            continue
        waits.sort(key=lambda x: -x["flow"])
        options.append({"drop": d, "waits": waits,
                        "avg_flow": round(sum(x["flow"] for x in waits) / len(waits), 3)})
    options.sort(key=lambda x: -x["avg_flow"])
    return {"ok": True, "options": options,
            "detail": {"seen": seen, "late": late, "locked": locked}}


if __name__ == "__main__":
    from tiles import tile_from_str as tf
    counts = [0] * 27
    for x in ["3万", "4万", "5万", "6万", "6万", "7万", "8万", "8万", "1条", "2条", "3条", "5条", "9条"]:
        counts[tf(x)] += 1
    # 老师牌例：有人碰2万(锁3), 中后期才打出2万一次(生张晚现)
    rec = {
        "opp_melds": {"right": [{"tile": "2万", "kind": "peng"}]},
        "river": {"left": ["1筒", "2筒", "9条", "8条"],
                  "right": ["3万", "6万", "2万", "8万"]},
    }
    seen, late, locked = seen_and_timing(rec, counts, [])
    for nm in ("2万", "7万", "5万"):
        t = tf(nm)
        print("%s 已见%d 晚现%d 锁%d → 流通分%.2f" %
              (nm, seen[t], late[t], locked[t], flow_score(t, seen, late, locked)))
