# -*- coding: utf-8 -*-
"""清一色对攻：我和对家同门清一色时，精确避铳 + 防喂牌 + 被拿死判断。

用户核心场景（2026-12-08）：
  "我和对家做清一色，对家收条我也收条……对家手里可能的排列组合，他需要什么、
   我不能打给他放铳、我需要的牌有没有被他拿死，从而改变我自己手里的牌。"

原理（纯确定性枚举，非黑箱、非采样）：
  1. 读牌认对家的清一色门：复用引擎 qing_read（已验证：独占门 88.2% 精确率）。
  2. 把"对家在冲该门"喂进 wait_infer 枚举器 → 只在该门列他的和牌形
     → 得到"清一色对家真正听什么"（精确听口 + 每种落胡比例 + 剩余张）。
  3. 我每张候选出牌 → 落在对家胡牌形里的比例 = 精确放铳率；落在对家目标门 = 喂牌。
  4. 我要等的进张（最快听牌口径）→ 对照对家听口 + 全场剩余 → 竞争张/被拿死判断。

只读明牌（手牌/牌河/副露/定缺），绝不读对手暗牌。
只输出建议面板，不改主 pick（防守力度由既有 race/ev_ledger 在等价档内处理）。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE,):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SUITS = ("万", "筒", "条")
_SEAT_PID = {"left": 1, "top": 2, "right": 3}


def _ti(name):
    """'9万' -> 主目录编码 8（万0-8 筒9-17 条18-26）。解析失败返回 None。"""
    try:
        return {"万": 0, "筒": 9, "条": 18}[name[1]] + int(name[0]) - 1
    except Exception:
        return None


def _get_qing_readers(rec):
    """复用引擎已验证的清一色读牌（帧内缓存，不重复计算）。返回 readers list。"""
    try:
        import engine_adapter
        td = engine_adapter.threat_detail_cached(rec, for_decision=True)
        qing = (td or {}).get("qing") or {}
        return qing.get("readers") or []
    except Exception:
        return []


def _build_seen(rec):
    """权威已见张（含我手牌 + 四家牌河 + 四家副露），与 fastest_ting 口径一致。"""
    seen = [0] * 27

    for n in (rec.get("hand") or []):
        i = _ti(str(n))
        if i is not None:
            seen[i] += 1
    for _s, river in (rec.get("river") or {}).items():
        for t in (river or []):
            i = _ti(str(t))
            if i is not None:
                seen[i] += 1
    for _s, ms in (rec.get("melds") or {}).items():
        for m in (ms or []):
            try:
                if isinstance(m, dict):
                    tname, kind = str(m.get("tile", "")), str(m.get("kind", "pong")).lower()
                else:
                    tname = "%d%s" % (int(m[0]) % 9 + 1, ("万", "筒", "条")[int(m[0]) // 9])
                    kind = str(m[1]).lower() if len(m) > 1 else "pong"
                i = _ti(tname)
                if i is None:
                    continue
                n = 4 if ("gang" in kind or "kong" in kind or "杠" in kind) else 3
                seen[i] += n
            except Exception:
                pass
    return [max(0, min(4, s)) for s in seen]


def _seat_duelers(readers, main_suit):
    """筛出「与我在同门对攻」的对家（读牌 conf 够高才认）。"""
    out = []
    for r in readers or []:
        if not isinstance(r, dict):
            continue
        if r.get("target_suit") != main_suit:
            continue
        if float(r.get("conf") or 0) < 0.5:
            continue
        seat = r.get("seat")
        if seat in ("left", "top", "right"):
            out.append((seat, r))
    return out


def duel(rec, sol):
    """清一色对攻主入口。

    sol: solver_bridge 的求解结果（含 main_suit / rows / pick）。
    返回 dict 或 None（无对攻场景）。只产出建议数据，不改 sol["pick"]。
    """
    main_suit = sol.get("main_suit")
    if main_suit is None:
        return None
    try:
        main_suit = int(main_suit)
    except (TypeError, ValueError):
        return None
    if not (0 <= main_suit < 3):
        return None

    readers = _get_qing_readers(rec)
    duelers = _seat_duelers(readers, main_suit)
    if not duelers:
        return None

    # 防护：对攻家必须「已打过非缺门」——做清一色的行为证据是"不打目标门、打别的门"，
    # 若该家牌河还全是缺门牌（仍在打缺阶段），"做清一色"只是定缺格局的猜测，不是行为，
    # 不认对攻（避免把还在打缺门的对手当同门对攻家，误触发避铳）。
    _qb = rec.get("que_by_seat") or {}
    _rivers = rec.get("river") or {}

    def _exposed(seat):
        _qraw = _qb.get(seat) if isinstance(_qb, dict) else None
        _qi = {"万": 0, "筒": 1, "条": 2}.get(str(_qraw)[:1]) if _qraw else None
        for _t in (_rivers.get(seat) or []):
            _i = _ti(str(_t))
            if _i is None:
                continue
            if _qi is None or _i // 9 != _qi:
                return True     # 打过非缺门 → 已暴露做牌方向
        return False

    duelers = [(s, r) for s, r in duelers if _exposed(s)]
    if not duelers:
        return None

    # --- 把「对家做清一色」的读牌结论同步进 goals，让 ev_ledger 用高赔付避铳 ---
    # goal_infer 可能只判成平胡（pay=1），这里用 qing_read 的确定结论把对攻家
    # 的 main_goal 抬到清一色（pay=4）——同一放铳率，喂清一色家赔 2^番 真倍数，
    # race 等价档 tie-break 才能真的避开大牌铳。
    try:
        _goals = sol.get("_goals")
        if isinstance(_goals, dict):
            _seats = _goals.get("seats") or {}
            for seat, r in duelers:
                _sd = dict(_seats.get(seat) or {})
                _mg = dict(_sd.get("main_goal") or {})
                if not _mg.get("big") or _mg.get("key") != "qing":
                    _sd["main_goal"] = {
                        "key": "qing", "big": True, "name": "清一色",
                        "qing_conf": r.get("conf"), "qing_seat": seat,
                    }
                    _seats[seat] = _sd
            _goals["seats"] = _seats
    except Exception:
        pass

    try:
        import wait_infer as wi
        import fastest_ting as _ft
    except Exception:
        return None

    seen = _build_seen(rec)
    out = {
        "ok": True,
        "my_suit": main_suit,
        "my_suit_name": SUITS[main_suit],
        "duelers": [],
        "danger_tiles": {},   # {牌名: {danger, alive, from}}  我打这些会放铳对家
        "rows": [],           # 我每张候选出牌的精确放铳/喂牌
        "contested": [],      # 我要的进张里，被对家盯上/拿死的
    }

    # --- 1. 逐家精确枚举对家听口（约束在他冲的清一色门内） ---
    danger_tiles = {}
    seat_waits = {}   # {seat: {tile_idx: read_pct}}  供写回 danger_each 用
    for seat, r in duelers:
        inf = wi.infer_seat(rec, seat, qing_suit=main_suit)
        waits = []
        seat_waits[seat] = {}
        for w in (inf.get("waits") or []):
            p = w.get("read_pct", w.get("pct", 0)) or 0
            if p <= 0:
                continue
            waits.append({
                "tile": w["tile"], "idx": w["idx"],
                "pct": w.get("pct"), "read_pct": w.get("read_pct"),
                "alive": w.get("alive", 0),
            })
            seat_waits[seat][w["idx"]] = p
        out["duelers"].append({
            "seat": seat, "conf": r.get("conf"),
            "fan_level": r.get("fan_level"), "fan_reason": r.get("fan_reason"),
            "exact": inf.get("exact"), "shapes_n": inf.get("shapes_n"),
            "waits": waits,
            "top_waits": [w["tile"] for w in (inf.get("top_waits") or [])],
            "reason": r.get("reason"),
        })
        for w in waits:
            t = w["tile"]
            prev = danger_tiles.get(t)
            d = {"danger": round(w["read_pct"], 1), "alive": w["alive"], "from": seat}
            if prev is None or d["danger"] > prev["danger"]:
                danger_tiles[t] = d
    out["danger_tiles"] = danger_tiles

    # --- 2. 我每张候选出牌：精确放铳率 + 是否喂牌给对家 ---
    # 同时把「清一色约束下的精确放铳率」写回 sol["rows"] 的 danger_each[seat]，
    # 让 ev_ledger/race 的等价档 tie-break 用上更准的放铳赔付（只改等价档，不降向听/进张）。
    for row in (sol.get("rows") or []):
        drop = row.get("drop")
        di = _ti(drop)
        if di is None:
            continue
        suit = di // 9
        d = danger_tiles.get(drop)
        # 喂牌判定：打的是对家清一色门（=我的主门）且不是绝张 → 喂牌给对家
        is_target_suit = (suit == main_suit)
        alive = d["alive"] if d else max(0, 4 - seen[di])
        feed = is_target_suit and alive > 0
        qing_danger = (d["danger"] if d else 0.0)   # 精确放铳率(落在对家胡牌形比例)
        out["rows"].append({
            "drop": drop,
            "qing_danger": qing_danger,
            "feed": feed,
            "feed_reason": ("喂%s门清一色" % SUITS[main_suit]) if feed else "",
            "alive": alive,
            "st": (row.get("best") or {}).get("st"),   # 向听（供避铳落点用）
            "ukeire": (row.get("best") or {}).get("ukeire", 0),
        })
        # 写回：覆盖对攻家的逐家放铳率（精确值），供 ev_ledger 分家赔付用
        row["qing_danger"] = qing_danger
        each = row.get("danger_each")
        if not isinstance(each, dict):
            # wait_infer 通用枚举早期降级（可用牌>40）没给逐家值：
            # 用启发式 danger 作兜底铺满三家，再覆盖对攻家为清一色约束精确值。
            _base = float(row.get("exact_danger", row.get("danger", 0)) or 0)
            each = {"left": _base, "top": _base, "right": _base}
        for seat in seat_waits:
            p = seat_waits[seat].get(di, 0.0)
            each[seat] = round(p / 100.0, 3)   # read_pct 百分数 → 小数
        row["danger_each"] = each

    # --- 3. 我的进张里，哪些被对家盯上/拿死（竞争张） ---
    # 复用最快听牌口径：对每张候选 drop 逐张枚举进张明细，与对家精确听口求交集。
    ft = _ft.compute(rec)
    contested = {}
    for ft_row in (ft.get("rows") or []):
        for u in (ft_row.get("ukeire") or []):
            t = u.get("tile")
            dd = danger_tiles.get(t)
            if not dd:
                continue
            # 既是我的进张、又落在对家胡牌形里 → 竞争张
            key = t
            cur = contested.get(key)
            rec_entry = {
                "tile": t,
                "my_remain": u.get("remain", 0),
                "opp_wait": dd["danger"],       # 对家听它的概率(落胡比例)
                "alive": dd["alive"],
                # 拿死风险：剩余少 + 对家高度听它
                "dead_risk": round(dd["danger"] * (1.0 if dd["alive"] <= 1 else 0.3), 1),
            }
            if cur is None or rec_entry["dead_risk"] > cur["dead_risk"]:
                contested[key] = rec_entry
    out["contested"] = sorted(contested.values(), key=lambda x: -x["dead_risk"])

    # --- 4. 避铳建议（纯数据，不改 pick） ---
    rows_sorted = sorted(out["rows"], key=lambda x: (x["qing_danger"],))
    out["safe_drops"] = [r["drop"] for r in rows_sorted if r["qing_danger"] <= 0]
    out["feed_drops"] = [r["drop"] for r in rows_sorted if r["feed"]]
    out["note"] = (
        "清一色对攻：枚举对家%s门和牌形，精确算每张候选的放铳率；"
        "标注喂牌与竞争张(我要的他也盯着)。只报数不接管出牌。" % SUITS[main_suit]
    )
    return out


if __name__ == "__main__":
    import json
    # 真实血战对攻格局：我缺筒做条；对家缺万、一直打筒 → 也在做条；
    # 左/右两家缺条（走了）→ 条只有我和对家两家要，qing_read 才会报。
    rec = {
        "hand": list("2万5万7万9万1条2条2条3条4条5条6条6条8条9条"
                     .replace("万", "万,").replace("条", "条,").rstrip(",").split(",")),
        "que": "筒",
        "que_by_seat": {"left": "条", "top": "万", "right": "条"},
        "river": {
            "left": ["1条", "4条", "9条", "2条"],          # 缺条，打条
            "top": ["2筒", "5筒", "8筒", "1筒", "3筒"],    # 缺万，一直打筒 → 做条
            "right": ["3条", "6条", "8条"],                # 缺条，打条
            "center": ["9筒"],
        },
        "melds": {"self": [], "left": [], "top": [], "right": []},
        "remaining": 40,
    }
    from solver_bridge import solve_from_rec
    sol = solve_from_rec(rec)
    print("主门:", sol.get("main_suit_name"), "→ 打", sol.get("pick"))
    r = duel(rec, sol)
    print(json.dumps(r, ensure_ascii=False, indent=2)[:3000])
