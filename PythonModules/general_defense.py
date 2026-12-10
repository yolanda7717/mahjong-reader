# -*- coding: utf-8 -*-
"""一般大牌防守：对手做清一色(大清)、我不做同门时，分层躲铳。

用户口径（2026-12-08，焊死）：
  1. 对手平胡 → 不为躲铳改最优牌（无所谓）
  2. 对手清一色等大牌(3番起) → 必要防守：同向听档内可牺牲少量进张躲大铳
  3. 我缺的那门 → 必打、没得躲 → 永不防守
  4. 对家做我缺的那门 → 我缺门必打，专心做自己，不防守

与 qing_duel 分工：
  - qing_duel       = 对攻（我主门 = 对家清一色门）
  - general_defense = 一般防守（对家清一色门 ≠ 我主门；我在做别的牌/平胡）

原理（确定性枚举，非黑箱、非采样）：
  1. 读牌认威胁家：qing_read（定缺格局+打牌排除，已验证 独占门88.2%）筛出
     conf≥0.5、fan_level=daqing、已暴露方向的清一色家；再用 goal_infer
     交叉验证——两套独立信号一致才高置信采信，矛盾则降置信（读牌准度）。
  2. 把"他在冲该门"喂进 wait_infer → 只在该门列他的和牌形 → 精确听口。
  3. 我每张候选 → 落在他胡牌形的比例 = 精确放铳率；落在他的清一色门 = 喂牌。
  4. 落点（solver_bridge._enforce_general_defense）：当前 pick 喂他 →
     同向听档内换安全张（牺牲进张≤3）。

只读明牌（手牌/牌河/副露/定缺），绝不读对手暗牌。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from qing_duel import _build_seen, _get_qing_readers, _ti

SUITS = ("万", "筒", "条")


def _que_idx(rec):
    q = rec.get("que")
    if isinstance(q, dict):
        q = q.get("suit") or q.get("name")
    if q is None:
        return None
    return {"万": 0, "筒": 1, "条": 2}.get(str(q).strip()[:1]) if str(q).strip() else None


def _get_goals(rec, sol):
    g = sol.get("_goals")
    if isinstance(g, dict) and g.get("ok"):
        return g
    try:
        import goal_infer as _gi
        return _gi.infer_all(rec, deep=False)
    except Exception:
        return None


def threat_seats(rec, sol, readers=None):
    """筛出「一般大牌威胁家」（清一色·大清，非对攻、非我缺门）。含 goal_infer 交叉验证。"""
    if readers is None:
        readers = _get_qing_readers(rec)
    my_que = _que_idx(rec)
    main_suit = sol.get("main_suit")
    goals = _get_goals(rec, sol)
    goal_seats = (goals or {}).get("seats") or {}

    qb = rec.get("que_by_seat") or {}
    rivers = rec.get("river") or {}

    def _exposed(seat):
        qraw = qb.get(seat) if isinstance(qb, dict) else None
        qi = {"万": 0, "筒": 1, "条": 2}.get(str(qraw)[:1]) if qraw else None
        for t in (rivers.get(seat) or []):
            i = _ti(str(t))
            if i is None:
                continue
            if qi is None or i // 9 != qi:
                return True     # 打过非缺门 → 已暴露做牌方向
        return False

    out = []
    for r in readers or []:
        if not isinstance(r, dict):
            continue
        if r.get("fan_level") != "daqing":       # 素清(2番)不弃胡，用户口径
            continue
        conf = float(r.get("conf") or 0)
        if conf < 0.5:
            continue
        seat = r.get("seat")
        if seat not in ("left", "top", "right"):
            continue
        target_suit = r.get("target_suit")
        if target_suit is None:
            continue
        if my_que is not None and target_suit == my_que:      # 我缺那门必打不防
            continue
        if main_suit is not None and target_suit == main_suit:  # 对攻交给 qing_duel
            continue
        if not _exposed(seat):
            continue

        # goal_infer 交叉验证（读牌准度）：两套独立信号一致才高置信，矛盾则降置信
        cross = None
        gd = goal_seats.get(seat) or {}
        mg = gd.get("main_goal") or {}
        if mg:
            if mg.get("key") == "qing" and mg.get("big"):
                cross = "印证"
                conf = min(0.92, conf + 0.05)
            elif mg.get("key") == "flat":
                cross = "矛盾"
                conf -= 0.10
        if conf < 0.5:
            continue

        out.append({"seat": seat, "reader": r, "target_suit": target_suit,
                    "conf": round(conf, 3), "cross": cross,
                    "fan_level": r.get("fan_level"), "fan_reason": r.get("fan_reason")})
    return out


def defend(rec, sol):
    """一般大牌防守主入口。返回 dict 或 None。只产数据，不改 sol["pick"]。"""
    readers = _get_qing_readers(rec)
    threats = threat_seats(rec, sol, readers)
    if not threats:
        return None
    try:
        import wait_infer as wi
    except Exception:
        return None

    seen = _build_seen(rec)
    out = {"ok": True, "threats": [], "danger_tiles": {}, "rows": [],
           "safe_drops": [], "feed_drops": [], "note": ""}

    danger_tiles = {}
    seat_waits = {}
    for th in threats:
        seat = th["seat"]
        suit = th["target_suit"]
        inf = wi.infer_seat(rec, seat, qing_suit=suit)
        waits = []
        seat_waits[seat] = {}
        for w in (inf.get("waits") or []):
            p = w.get("read_pct", w.get("pct", 0)) or 0
            if p <= 0:
                continue
            waits.append({"tile": w["tile"], "idx": w["idx"],
                          "pct": w.get("pct"), "read_pct": w.get("read_pct"),
                          "alive": w.get("alive", 0)})
            seat_waits[seat][w["idx"]] = p
        out["threats"].append({
            "seat": seat, "suit": SUITS[suit], "conf": th["conf"],
            "fan_level": th["fan_level"], "fan_reason": th["fan_reason"],
            "exact": inf.get("exact"), "shapes_n": inf.get("shapes_n"),
            "waits": waits,
            "top_waits": [w["tile"] for w in (inf.get("top_waits") or [])],
            "cross": th.get("cross"), "reason": th["reader"].get("reason"),
        })
        for w in waits:
            t = w["tile"]
            prev = danger_tiles.get(t)
            d = {"danger": round(w["read_pct"], 1), "alive": w["alive"], "from": seat}
            if prev is None or d["danger"] > prev["danger"]:
                danger_tiles[t] = d
    out["danger_tiles"] = danger_tiles

    target_suits = {th["seat"]: th["target_suit"] for th in threats}
    for row in (sol.get("rows") or []):
        drop = row.get("drop")
        di = _ti(drop)
        if di is None:
            continue
        suit = di // 9
        d = danger_tiles.get(drop)
        feed_seats = [s for s, ts in target_suits.items() if suit == ts]
        alive = d["alive"] if d else max(0, 4 - seen[di])
        feed = bool(feed_seats) and alive > 0
        danger = (d["danger"] if d else 0.0)
        out["rows"].append({
            "drop": drop, "danger": danger, "feed": feed,
            "feed_seats": feed_seats, "alive": alive,
            "st": (row.get("best") or {}).get("st"),
            "ukeire": (row.get("best") or {}).get("ukeire", 0),
        })
        # 写回精确放铳率：覆盖威胁家的放铳率为「清一色门约束」精确值，供 ev_ledger 分家赔付
        each = row.get("danger_each")
        if not isinstance(each, dict):
            base = float(row.get("exact_danger", row.get("danger", 0)) or 0)
            each = {"left": base, "top": base, "right": base}
        for seat in seat_waits:
            p = seat_waits[seat].get(di, 0.0)
            each[seat] = round(p / 100.0, 3)
        row["danger_each"] = each

    rows_sorted = sorted(out["rows"], key=lambda x: (x["danger"],))
    out["safe_drops"] = [r["drop"] for r in rows_sorted if r["danger"] <= 0]
    out["feed_drops"] = [r["drop"] for r in rows_sorted if r["feed"]]
    suit_names = "、".join(sorted({SUITS[th["target_suit"]] for th in threats}))
    out["note"] = ("一般大牌防守：对手做%s清一色(大清)、我不做同门；精确算每张候选"
                   "放铳率并标注喂牌。平胡不躲、我缺门必打不躲。" % suit_names)
    return out
