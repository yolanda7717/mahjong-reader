# -*- coding: utf-8 -*-
"""整场局面模型 (board model) —— 把一桌牌当成一个活的整体来看。

用户 2026-12-06 的核心批评：
  "定缺、手牌、牌河、副露，你从来没有当成一个整体来看过。
   整体看完再来分析自己的牌，看对家打出的牌再来调整自己的牌，
   这不是一整套连环的逻辑吗？"

老做法（错）：定缺算一个、牌河算一个、副露算一个、手牌算一个，最后拼一起。
新做法（本模块）：先把四家的**全部可见信息**融合成一个统一的局面状态，
  再从"整体格局"出发反过来看自己这张牌该不该打 —— 因为一张牌的价值
  取决于别人要不要、牌河还剩几张、对手在做什么门，脱离开整桌谈单张没有意义。

动态性：每打一手，feed_discard() 把新牌喂进模型，重算对手意图和牌河时序，
  下一手的判断就变了。这是连环逻辑，不是一次性快照。

信息边界：只用明牌（四家牌河/副露/定缺 + 自己手牌 + 剩余）。绝不读对手暗牌。

牌编码：0-8万 9-17筒 18-26条（与主目录 tiles.py 一致）
"""
from collections import Counter

SUITS = ("万", "筒", "条")
_BASE = {"万": 0, "筒": 9, "条": 18}


def ti(name):
    s = str(name).strip()
    return _BASE[s[1]] + int(s[0]) - 1


def tn(i):
    return "%d%s" % (i % 9 + 1, SUITS[i // 9])


def suit(t):
    return t // 9


class BoardModel:
    def __init__(self, rec):
        self.hand = [ti(x) for x in (rec.get("hand") or []) if str(x).strip() and str(x).strip() != "?"]
        self.hand_cn = [tn(x) for x in self.hand]
        self.seats = ("left", "top", "right")
        # 四家定缺
        qb = rec.get("que_by_seat") or {}
        myq = rec.get("que")
        if isinstance(myq, dict):
            myq = myq.get("suit") or myq.get("name")
        self.que = {SUITS.index(str(myq)[0]): None} if False else {}
        mi = SUITS.index(str(myq)[0]) if myq and str(myq)[0] in SUITS else None
        self.my_que = mi
        self.que_idx = {}
        for s in self.seats:
            q = qb.get(s) if isinstance(qb, dict) else None
            self.que_idx[s] = SUITS.index(str(q)[0]) if q and str(q)[0] in SUITS else None
        # 四家牌河（时序保留）
        river = rec.get("river") or {}
        self.river = {s: [ti(x) for x in (river.get(s) or [])
                          if str(x).strip() and str(x).strip()[0:1] in "123456789"]
                      for s in self.seats}
        self.my_river = [ti(x) for x in (river.get("center") or river.get("self") or [])
                         if str(x).strip() and str(x).strip()[0:1] in "123456789"]
        # 四家副露
        melds = rec.get("melds") or {}
        self.melds = {}
        for s in self.seats + ("center", "self"):
            ms = melds.get(s) or []
            arr = []
            for m in ms:
                try:
                    t = m.get("tile") if isinstance(m, dict) else None
                    k = str(m.get("kind", "pong")) if isinstance(m, dict) else str(m[1] if len(m) > 1 else "pong")
                    if t:
                        arr.append((ti(t), 4 if any(x in k.lower() for x in ("kong", "gang")) else 3))
                except Exception:
                    pass
            if arr:
                self.melds[s] = arr
        self.my_melds = self.melds.get("center") or self.melds.get("self") or []
        self.hu = {s: bool((rec.get("hu") or {}).get(s)) for s in self.seats}
        self.turn = int(rec.get("turn") or 0) or max(
            0, (60 - int(rec.get("remaining") or 60)) // 4)

    # ---------- 整体画像 ----------
    def picture(self):
        """把整桌融合成一个全局画像。这是"整体看完"那一步。"""
        # 每门几家要：看四家定缺
        lack = Counter()
        known = 0
        for q in list(self.que_idx.values()) + [self.my_que]:
            if q is not None:
                lack[q] += 1
                known += 1
        demand = {s: known - lack[s] for s in range(3)}   # 几家要这门
        unknown = 4 - known
        demand_hi = {s: demand[s] + unknown for s in range(3)}  # 最坏情况

        # 全场已见牌（明牌）：手牌 + 四家牌河 + 所有副露 + 自己牌河
        seen = Counter(self.hand)
        for s in self.seats:
            seen.update(self.river[s])
        seen.update(self.my_river)
        for arr in self.melds.values():
            for t, n in arr:
                seen[t] += n
        alive = {t: max(0, 4 - seen.get(t, 0)) for t in range(27)}  # 每种还剩几张

        # 每家的意图画像（从整体信息推）
        intents = {}
        for s in self.seats:
            intents[s] = self._intent(s, demand)

        return {
            "demand": demand, "demand_hi": demand_hi, "known": known,
            "lack": dict(lack), "seen": dict(seen), "alive": alive,
            "intents": intents, "turn": self.turn,
            "my_que": self.my_que, "n_alive": sum(alive.values()),
        }

    def _intent(self, seat, demand):
        """从一家牌河+副露推他在做什么、缺不缺、听牌嫌疑。全用可见信息。"""
        disc = self.river[seat]
        mlds = self.melds.get(seat, [])
        q = self.que_idx[seat]
        # 副露集中在哪门 → 路线定型
        meld_suits = Counter(suit(t) for t, n in mlds)
        main_suit = meld_suits.most_common(1)[0][0] if meld_suits else None
        # 牌河近几手（时序：最近打的暴露当前需求）
        recent = disc[-4:]
        recent_suits = Counter(suit(t) for t in recent)
        # 打某门多 = 那门对他没用（可能缺，或已经做清）
        dumped = Counter(suit(t) for t in disc)
        # 听牌嫌疑：副露≥2 且巡数晚
        tenpai_susp = min(0.9, 0.15 * len(mlds) + 0.02 * self.turn)
        return {
            "que": q, "meld_n": len(mlds), "main_suit": main_suit,
            "meld_suits": dict(meld_suits), "recent": [tn(t) for t in recent],
            "dumped_suits": dict(dumped), "tenpai_susp": round(tenpai_susp, 2),
            "discard_n": len(disc),
        }

    # ---------- 站在整体上看自己的牌 ----------
    def analyze_hand(self):
        """张牌的"全局价值"——脱开整桌谈单张没有意义。

        一张牌值不值，取决于：
          1. 它那门对手要不要（要的人少 = 流通快 = 好做）
          2. 全场还剩几张（绝张没用）
          3. 它在我手里的形状（对子/搭子/孤张）
        """
        pic = self.picture()
        cnt = Counter(self.hand)
        cards = []
        for t in sorted(set(self.hand)):
            s = suit(t)
            n = cnt[t]
            alive = pic["alive"][t]
            d = pic["demand"][s]
            # 全局价值分：本门几家要(d小=流通快=好) + 剩余张数 + 手上成搭
            flow = (4 - d) * 3              # 要的人越少，这门越"干净"
            scarcity = min(alive, 4)        # 还剩几张
            shape = {4: 6, 3: 5, 2: 4, 1: 0}.get(n, 0)  # 刻>对>单
            val = flow + scarcity + shape
            cards.append({"tile": tn(t), "idx": t, "suit": SUITS[s],
                          "count": n, "alive": alive, "demand": d,
                          "global_value": val})
        cards.sort(key=lambda c: -c["global_value"])
        # 该清的门：缺门优先（血战铁律），其次全局价值最低的门
        return {"cards": cards, "picture": pic}

    # ---------- 动态：对手打一张，重看整桌 ----------
    def feed_discard(self, seat, tile):
        """对手打出一张 → 喂进模型 → 重算他的意图。连环更新。"""
        if seat in self.river:
            self.river[seat].append(ti(tile) if isinstance(tile, str) else tile)
            self.turn += 1
        return self._intent(seat, self.picture()["demand"])

    # ---------- 假设：我打这张后，整桌怎么变 ----------
    def what_if(self, tile):
        """打这张的全局后果：手牌变薄后，剩下的牌在整桌里还站不站得住。"""
        t = ti(tile)
        before = self.analyze_hand()
        hand2 = list(self.hand)
        if t in hand2:
            hand2.remove(t)
        save = self.hand
        self.hand = hand2
        try:
            after = self.analyze_hand()
        finally:
            self.hand = save
        # 打掉后手牌整体价值变化（掉得越少越好）
        v_before = sum(c["global_value"] * c["count"] for c in before["cards"])
        v_after = sum(c["global_value"] * c["count"] for c in after["cards"])
        return {"drop": tn(t), "value_loss": v_before - v_after,
                "alive_after": before["picture"]["alive"][t],
                "demand_of_suit": before["picture"]["demand"][suit(t)]}


if __name__ == "__main__":
    rec = {
        "hand": ["9万", "9万", "8万", "5万", "2筒", "7筒", "7筒", "3万"],
        "que": "条",
        "que_by_seat": {"left": "条", "top": "万", "right": "筒"},
        "river": {
            "left": ["1万", "2万", "3万", "5筒"],
            "top": ["7条", "8条", "9条", "2条"],
            "right": ["1筒", "2筒", "3筒", "6万"],
        },
        "melds": {"left": [{"tile": "3万", "kind": "pong"}]},
        "hu": {}, "remaining": 40,
    }
    bm = BoardModel(rec)
    pic = bm.picture()
    print("=== 整桌画像 ===")
    print("每门几家要:", {SUITS[k]: v for k, v in pic["demand"].items()}, "| 已知定缺:", pic["known"])
    for s in bm.seats:
        it = pic["intents"][s]
        print(" %s: 缺%s 副露%d 主门%s 听牌嫌疑%s 最近打%s" % (
            s, SUITS[it["que"]] if it["que"] is not None else "?",
            it["meld_n"], SUITS[it["main_suit"]] if it["main_suit"] is not None else "-",
            it["tenpai_susp"], it["recent"]))
    print("\n=== 站在整体看自己的牌 ===")
    an = bm.analyze_hand()
    for c in an["cards"]:
        print("  %s 手上%d张 全场剩%d 本门%d家要 全局价值%d" % (
            c["tile"], c["count"], c["alive"], c["demand"], c["global_value"]))
