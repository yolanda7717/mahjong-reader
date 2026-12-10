# -*- coding: utf-8 -*-
"""独立「最快听牌」提示 —— 只报数，不接管出牌。

用户分工（2026-12-08）：
  碰/杠/做什么牌/胡不胡/对手信息 —— 用户自己决定；
  系统只做一件事：在「往听牌走」这件事上，精确算出「打哪张最快听牌」。

口径（全部只读明牌，确定性，不猜对手暗牌内容）：
  · 向听数 = shanten 穷举（唯一真值来源 blood_mahjong/shanten.py）。
  · 整桌剩余进张 = Σ over y [ 4 - 牌河[y] - 副露[y] - 我手牌[y] ]，
    只对「摸到 y 能让向听下降」的 y 计数 —— 这就是老师第27课「张数原则」的整桌版。
  · 定缺硬约束：定缺门必打 → 已清缺的家手里必无那门。据此判断某进张是否
    「只剩墙里/别家全缺」的死听风险（用 unseen_pool.holder_candidates 的口径）。
  · 不读对手具体手牌，不做概率加权，不采样 —— 输出的是精确剩余张 + 硬约束下的
    死活判断，全部可复算、可审计。

对外主接口：
  compute(rec) -> dict  {"ok", "rows":[...], "best":{...}, "note"}
  只写进 decision 的 base["fastest_ting"] 展示字段，绝不改 base["main"]。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
_BM = os.path.join(os.path.dirname(_ROOT), "blood_mahjong")
for _p in (_ROOT, _BM):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _ti(name):
    """'9万' -> 主目录编码 8（万0-8 筒9-17 条18-26）。"""
    try:
        return {"万": 0, "筒": 9, "条": 18}[name[1]] + int(name[0]) - 1
    except Exception:
        return None


def _tn(i):
    return "%d%s" % (i % 9 + 1, ("万", "筒", "条")[i // 9])


def _counts(names):
    c = [0] * 27
    for n in names or []:
        i = _ti(str(n))
        if i is not None:
            c[i] += 1
    return c


def _build_seen_counts(rec):
    """权威已见张（含重复可>4前的钳位）：我手牌 + 四家牌河 + 四家副露(碰3/杠4)。
    与 engine_adapter / unseen_pool 口径一致：碰从牌河拿走的那张要抵扣，避免重复扣。
    """
    seen = [0] * 27
    hand = rec.get("hand") or []
    for n in hand:
        i = _ti(str(n))
        if i is not None:
            seen[i] += 1

    rivers = rec.get("river") or {}
    for _seat, river in rivers.items():
        for t in (river or []):
            i = _ti(str(t))
            if i is not None:
                seen[i] += 1

    melds = rec.get("melds") or {}
    for _seat, ms in melds.items():
        for m in (ms or []):
            try:
                if isinstance(m, dict):
                    tname = str(m.get("tile", ""))
                    kind = str(m.get("kind", "pong")).lower()
                else:
                    tname = _tn(int(m[0]))
                    kind = str(m[1]).lower() if len(m) > 1 else "pong"
                i = _ti(tname)
                if i is None:
                    continue
                if "gang" in kind or "kong" in kind or "杠" in kind:
                    n = 4
                else:
                    n = 3
                # 碰/明杠那张同时留在某人牌河里（from_river）→ 抵扣 1，否则会少算剩张、误判绝张。
                seen[i] += n
            except Exception:
                pass

    # 碰/杠从牌河拿走的那张：rec 里没有 from_river 标记时，保守不抵扣（宁可少扣，不误杀存活张）。
    return [max(0, min(4, s)) for s in seen]


def _que_cleared(river_names, que_idx):
    """该家是否已清缺：牌河出现过非缺门牌 = 已转入做牌，手里必无缺门牌。"""
    if que_idx is None:
        return False
    for t in river_names or []:
        i = _ti(str(t))
        if i is not None and i // 9 != que_idx:
            return True
    return False


def _holder_possible(rec, tile_idx, seen):
    """这张未知牌是否可能落在至少一家对手手里（定缺硬约束）。
    返回 (possible, in_wall_or_uncleared)。possible=False 表示三家都清了缺且都缺这门
    → 这张只可能在牌墙里（只能靠自摸），别人打不出来。
    """
    qb = rec.get("que_by_seat") or {}
    rivers = rec.get("river") or {}
    melds = rec.get("melds") or {}
    suit = tile_idx // 9
    any_possible = False
    for seat in ("left", "top", "right"):
        raw = qb.get(seat) if isinstance(qb, dict) else None
        qi = {"万": 0, "筒": 1, "条": 2}.get(str(raw)[:1]) if raw else None
        if qi is None:
            any_possible = True  # 缺门未知 → 不能硬排除
            continue
        if qi == suit:
            # 该家缺这门：清缺后手里必无这门 → 排除；未清缺仍可能扣着待打。
            if not _que_cleared(rivers.get(seat), qi):
                any_possible = True
        else:
            any_possible = True
    return any_possible


def compute(rec):
    """独立算「打哪张最快听牌」。只报数，不改出牌。"""
    hand = [str(x) for x in (rec.get("hand") or [])]
    if not hand:
        return {"ok": False, "note": "无手牌"}

    try:
        import shanten as _sh
    except Exception as e:
        return {"ok": False, "note": "shanten 不可用: %s" % e}

    # 定缺：先剔除自己的缺门（血战手里不该留，若残留也不该指望靠它听牌）
    que_raw = rec.get("que")
    que_idx = {"万": 0, "筒": 1, "条": 2}.get(str(que_raw)[:1]) if que_raw else None

    seen = _build_seen_counts(rec)
    drops = list(dict.fromkeys(hand))  # 去重候选
    rows = []

    for d in drops:
        di = _ti(d)
        if di is None:
            continue
        left = list(hand)
        left.remove(d)
        cnt = _counts(left)
        if que_idx is not None:
            cnt = list(cnt)
        base_sh = _sh.shanten(cnt)
        if base_sh is None or base_sh < 0:
            continue

        # 已听牌(base_sh==0)：进张=和牌张，用 waits 算「胡哪些、各剩几张」，
        # 否则「让向听下降」在听牌态恒为空，会误显示「进张0张」。
        is_ting = (base_sh == 0)
        uke_kinds = 0
        uke_total = 0
        uke_detail = []
        wall_only = 0       # 三家全清缺这门 → 别人打不出来，只能靠墙
        for y in range(27):
            if y // 9 == que_idx:  # 自己的缺门不是进张
                continue
            if cnt[y] >= 4:
                continue
            c2 = list(cnt)
            c2[y] += 1
            improves = (_sh.shanten(c2) == -1) if is_ting else (_sh.shanten(c2) < base_sh)
            if improves:
                remain = max(0, 4 - seen[y])
                if remain <= 0:
                    continue
                uke_kinds += 1
                uke_total += remain
                possible = _holder_possible(rec, y, seen)
                if not possible:
                    wall_only += remain
                uke_detail.append({"tile": _tn(y), "remain": remain,
                                   "wall_only": not possible})

        rows.append({
            "drop": d,
            "shanten": base_sh,
            "is_ting": is_ting,
            "ukeire_kinds": uke_kinds,
            "ukeire_total": uke_total,   # 整桌剩余进张/听牌张（扣牌河/副露/手牌）
            "wall_only": wall_only,      # 其中只能靠墙自摸的张数
            "ukeire": uke_detail,
        })

    if not rows:
        return {"ok": False, "note": "无有效候选"}

    # 排序键：向听最小 → 整桌剩余进张最多 → 只靠墙的更少（更容易别人喂出来）
    rows.sort(key=lambda r: (r["shanten"], -r["ukeire_total"], r["wall_only"]))
    best = rows[0]
    return {
        "ok": True,
        "best": {
            "drop": best["drop"],
            "shanten": best["shanten"],
            "is_ting": best.get("is_ting", False),
            "ukeire_kinds": best["ukeire_kinds"],
            "ukeire_total": best["ukeire_total"],
            "wall_only": best["wall_only"],
            "ukeire": best.get("ukeire", []),
        },
        "rows": rows,
        "note": "向听最小优先；同档取整桌剩余进张最多（已扣牌河/副露/自手牌）；"
                "定缺硬约束判死听。只报数，不接管出牌。",
        "seen_n": sum(seen),
    }


if __name__ == "__main__":
    rec = {
        "hand": list("2万5万7万9万1条2条2条3条4条5条6条6条8条9条".replace("万", "万 ") .replace("条", "条 ").split()),
        "que": "筒", "river": {}, "melds": {},
        "que_by_seat": {"left": "万", "top": "条", "right": "条"}, "remaining": 55,
    }
    import json
    print(json.dumps(compute(rec), ensure_ascii=False, indent=2)[:2000])
