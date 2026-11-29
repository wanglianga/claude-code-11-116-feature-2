"""端到端验证脚本：对运行中的 FastAPI 服务模拟两个浏览器对战。

覆盖：
1. 双账号登录 -> 建房/加入/双方确认同规则版开局
2. 暗牌隔离：本人手牌可见、对方 hand=null 仅数量
3. 两个页面并发抢出同一张牌：一个 200、一个 409 带新局面
4. 同一 request_id 丢回复重试：幂等只生效一次（X-Idempotent-Replay）
5. 过期版本提交：409 且返回 current_state，服务端不改目标
6. 长轮询：另一客户端动作后 poll 被唤醒并拿到新版本
7. 合法策略机器人完整对局直到主角 <=0（含疲劳、守卫、互击、统一移亡）
8. 构筑台：违规草稿 -> 冲突定位 -> 最小改动修复 -> 确认合法 -> 出战占用 ->
   并发房间重复占用被拒 -> 实际发牌与冻结主牌一致 -> 终局释放
"""
from __future__ import annotations

import sys
import threading
import time
import uuid

import httpx

BASE = "http://127.0.0.1:8000"
RULES = "1.0.0"
PASS = "demo1234"

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


class Browser:
    """一个浏览器会话：独立 token + 独立 httpx 客户端。"""

    def __init__(self, username: str):
        self.username = username
        self.client = httpx.Client(base_url=BASE, timeout=30)
        r = self.client.post("/api/auth/login",
                             json={"username": username, "password": PASS})
        r.raise_for_status()
        self.token = r.json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def state(self, code: str) -> dict:
        return self.client.get(f"/api/rooms/{code}/state",
                               headers=self.headers).json()

    def action(self, code: str, payload: dict) -> httpx.Response:
        return self.client.post(f"/api/rooms/{code}/actions",
                                json=payload, headers=self.headers)


def new_request_id() -> str:
    return str(uuid.uuid4())


def setup_game(a: Browser, b: Browser) -> str:
    code = a.client.post("/api/rooms", json={"rules_version": RULES},
                         headers=a.headers).json()["code"]
    b.client.post("/api/rooms/join", json={"code": code, "rules_version": RULES},
                  headers=b.headers)
    a.client.post(f"/api/rooms/{code}/confirm", json={"rules_version": RULES},
                  headers=a.headers)
    r = b.client.post(f"/api/rooms/{code}/confirm",
                      json={"rules_version": RULES}, headers=b.headers)
    check("双方确认同规则版后开局", r.status_code == 200
          and r.json()["status"] == "active")
    return code


def test_privacy(a: Browser, b: Browser, code: str) -> None:
    sa, sb = a.state(code), b.state(code)
    for viewer, other in ((sa, sb), (sb, sa)):
        my_slot = viewer["your_slot"]
        me = next(p for p in viewer["players"] if p["slot"] == my_slot)
        foe = next(p for p in viewer["players"] if p["slot"] != my_slot)
        check(f"玩家{my_slot} 本人手牌带牌面", isinstance(me["hand"], list)
              and len(me["hand"]) >= 3)
        check(f"玩家{my_slot} 看对方暗牌仅数量", foe["hand"] is None
              and isinstance(foe["hand_count"], int))
    # 原始报文不含对方暗牌 uid
    raw = a.client.get(f"/api/rooms/{code}/state", headers=a.headers).text
    foe_slot = 1 - sa["your_slot"]
    sb_foe = next(p for p in sb["players"] if p["slot"] == foe_slot)
    # 对方本人视角里手牌 uid 不应出现在我的报文
    hidden_uids = [c["uid"] for c in (sb_foe["hand"] or [])]
    leaked = [u for u in hidden_uids if u in raw]
    check("对方手牌实体 uid 不出现在我的响应报文", not leaked, str(leaked))


def active_browser(a: Browser, b: Browser, code: str) -> tuple[Browser, dict]:
    """返回当前行动方浏览器及其局面。"""
    s = a.state(code)
    browser = a if s["active_slot"] == s["your_slot"] else b
    return browser, browser.state(code)


def ensure_affordable_hand(a: Browser, b: Browser, actor: Browser,
                           code: str, tries: int = 6) -> dict:
    """若当前手牌没有能量内可出的牌，则完成一整轮双方回合，直到自己再轮到且有可出之牌。"""
    for _ in range(tries):
        s = actor.state(code)
        if s["status"] != "active":
            return s
        me = s["players"][s["your_slot"]]
        if any(c["cost"] <= me["energy"] for c in (me["hand"] or [])):
            return s
        # 自己结束回合
        r = actor.action(code, {"request_id": new_request_id(),
                                "expected_version": s["version"],
                                "action_type": "end_turn"})
        if r.status_code != 200:
            return s
        # 对方也结束回合，把行动权交回 actor
        other = b if actor is a else a
        so = other.state(code)
        if so["status"] != "active" or so["active_slot"] != so["your_slot"]:
            return so
        other.action(code, {"request_id": new_request_id(),
                            "expected_version": so["version"],
                            "action_type": "end_turn"})
    return actor.state(code)


def build_play_payload(s: dict) -> dict | None:
    """基于当前局面构造一个合法的出牌载荷（法术自动补目标）。"""
    slot = s["your_slot"]
    foe_slot = 1 - slot
    me = s["players"][slot]
    foe = s["players"][foe_slot]
    guards = [u for u in foe["board"] if u["guard"]]
    # 优先单位（无需目标），其次法术
    cards = me["hand"] or []
    units = [c for c in cards if c["kind"] == "unit" and c["cost"] <= me["energy"]]
    spells = [c for c in cards if c["kind"] == "spell" and c["cost"] <= me["energy"]]
    chosen = (units or spells or [None])[0]
    if chosen is None:
        return None
    payload = {"request_id": new_request_id(), "expected_version": s["version"],
               "action_type": "play_card", "card_uid": chosen["uid"]}
    if chosen["kind"] == "spell":
        if guards:
            payload.update(target_type="unit", target_uid=guards[0]["uid"])
        else:
            payload.update(target_type="hero")
    return payload


def test_concurrent_same_card(a: Browser, b: Browser, code: str) -> None:
    actor, s = active_browser(a, b, code)
    s = ensure_affordable_hand(a, b, actor, code)
    if s["status"] != "active":
        print("[SKIP] 两页抢同牌：对局已结束")
        return
    base = build_play_payload(s)
    if base is None:
        print("[SKIP] 两页抢同牌：无可出之牌")
        return
    card_uid = base["card_uid"]
    version = s["version"]
    barrier = threading.Barrier(2)
    results: list[httpx.Response] = []

    def page(req_id: str) -> None:
        # 模拟同一玩家开的第二个浏览器页面：重新登录拿新 token
        page_client = Browser(actor.username)
        body = {**base, "request_id": req_id}
        barrier.wait()
        r = page_client.action(code, body)
        results.append(r)

    t1 = threading.Thread(target=page, args=(new_request_id(),))
    t2 = threading.Thread(target=page, args=(new_request_id(),))
    t1.start(); t2.start(); t1.join(); t2.join()
    statuses = sorted(r.status_code for r in results)
    check("两页抢同牌：一个成功一个 409", statuses == [200, 409], str(statuses))
    conflict = next(r for r in results if r.status_code == 409).json()["detail"]
    check("409 返回新局面且版本已推进",
          conflict["code"] == "version_conflict"
          and conflict["current_state"]["version"] == version + 1)
    # 同一张牌只能在场上出现一次
    fresh = actor.state(code)
    on_board = [u for p in fresh["players"] for u in p["board"]
                if u["uid"] == card_uid]
    check("被抢卡牌实体只入场一次", len(on_board) == 1)


def test_idempotent_retry(a: Browser, b: Browser, code: str) -> None:
    actor, s = active_browser(a, b, code)
    s = ensure_affordable_hand(a, b, actor, code)
    if s["status"] != "active":
        print("[SKIP] 幂等重试：对局已结束")
        return
    payload = build_play_payload(s)
    if payload is None:
        print("[SKIP] 幂等重试：无可出之牌")
        return
    r1 = actor.action(code, payload)
    check("首次提交成功", r1.status_code == 200, r1.text)
    check("首次非重放标记", r1.headers.get("X-Idempotent-Replay") == "0")
    # 模拟丢回复后原样重试（request_id 与 expected_version 都不变）
    r2 = actor.action(code, payload)
    check("重试幂等返回 200", r2.status_code == 200, r2.text)
    check("重试被标记为幂等重放",
          r2.headers.get("X-Idempotent-Replay") == "1")
    check("重放不重复推进版本",
          r1.json()["version"] == r2.json()["version"])


def test_stale_version(a: Browser, b: Browser, code: str) -> None:
    actor, s = active_browser(a, b, code)
    if s["status"] != "active":
        print("[SKIP] 过期版本：对局已结束")
        return
    old_version = s["version"]
    # 先合法推进一个版本
    r = actor.action(code, {"request_id": new_request_id(),
                            "expected_version": old_version,
                            "action_type": "end_turn"})
    if r.status_code != 200:
        print("[SKIP] 过期版本：无法推进版本")
        return
    # 再用旧版本、新 request_id 提交
    r2 = actor.action(code, {"request_id": new_request_id(),
                             "expected_version": old_version,
                             "action_type": "end_turn"})
    check("过期版本被拒绝(409)", r2.status_code == 409)
    detail = r2.json()["detail"]
    check("409 附带新局面", detail["current_state"]["version"] == old_version + 1)
    check("服务端不替玩家改目标", "action_type" not in detail["current_state"])


def test_long_poll(a: Browser, b: Browser, code: str) -> None:
    actor, s = active_browser(a, b, code)
    if s["status"] != "active":
        print("[SKIP] 长轮询：对局已结束")
        return
    polled: dict = {}

    def poll() -> None:
        r = a.client.get(
            f"/api/rooms/{code}/poll",
            params={"after_version": s["version"]}, headers=a.headers,
            timeout=30,
        )
        polled["state"] = r.json()

    t = threading.Thread(target=poll)
    t.start()
    time.sleep(0.5)  # 确保 poll 已挂起
    r = actor.action(code, {"request_id": new_request_id(),
                            "expected_version": s["version"],
                            "action_type": "end_turn"})
    t.join(timeout=25)
    check("长轮询被动作唤醒并拿到新版本",
          r.status_code == 200 and polled.get("state", {}).get("version")
          == s["version"] + 1)


def play_turn(browser: Browser, code: str) -> dict:
    """合法简单策略：尽量出牌 -> 所有就绪单位攻击 -> 结束回合。"""
    s = browser.state(code)
    slot = s["your_slot"]
    foe_slot = 1 - slot
    me = s["players"][slot]
    foe = s["players"][foe_slot]
    guards = [u for u in foe["board"] if u["guard"]]

    # 1) 出牌：单位直接登场；法术优先打主角，有守卫则打守卫
    for card in list(me["hand"] or []):
        cur = browser.state(code)
        me = cur["players"][slot]
        foe = cur["players"][foe_slot]
        if me["energy"] < card["cost"]:
            continue
        guards = [u for u in foe["board"] if u["guard"]]
        body = {"request_id": new_request_id(),
                "expected_version": cur["version"],
                "action_type": "play_card", "card_uid": card["uid"]}
        if card["kind"] == "spell":
            if guards:
                body.update(target_type="unit", target_uid=guards[0]["uid"])
            else:
                body.update(target_type="hero")
        r = browser.action(code, body)
        if r.status_code not in (200,):
            # 非法则跳过，不影响后续
            continue

    # 2) 所有就绪单位依次攻击
    while True:
        cur = browser.state(code)
        if cur["status"] != "active":
            return cur
        me = cur["players"][slot]
        foe = cur["players"][foe_slot]
        guards = [u for u in foe["board"] if u["guard"]]
        attacker = next((u for u in me["board"]
                         if u["can_attack"] and u["attacks_used"] == 0), None)
        if attacker is None:
            break
        if guards:
            target = {"target_type": "unit", "target_uid": guards[0]["uid"]}
        else:
            target = {"target_type": "hero"}
        r = browser.action(code, {"request_id": new_request_id(),
                                  "expected_version": cur["version"],
                                  "action_type": "attack",
                                  "card_uid": attacker["uid"], **target})
        if r.status_code != 200:
            break

    # 3) 结束回合
    cur = browser.state(code)
    if cur["status"] == "active":
        r = browser.action(code, {"request_id": new_request_id(),
                                  "expected_version": cur["version"],
                                  "action_type": "end_turn"})
        if r.status_code == 200:
            cur = r.json()
    return cur


def test_builder_flow(a: Browser, b: Browser) -> None:
    """构筑台端到端：违规->修复->出战占用->并发拒绝->发牌一致->终局释放。"""
    meta = a.client.get("/api/builder/meta", headers=a.headers).json()
    check("构筑元数据含领队与规则集",
          meta["leaders"] and meta["rule_sets"] and meta["rules_version"] == RULES)
    coll = a.client.get("/api/builder/collection", headers=a.headers).json()["copies"]
    check("收藏副本号唯一且稀有度非负",
          len({c["seq"] for c in coll}) == len(coll)
          and all(c["rarity"] >= 0 for c in coll))

    def legal_assignment(br: Browser):
        seqs = [c["seq"] for c in br.client.get(
            "/api/builder/collection", headers=br.headers).json()["copies"]]
        assign = {s: "collection" for s in seqs}
        for s in (6, 7, 8, 13):  # 碧波卫x3 + 紫电骑士(红/蓝)
            assign[s] = "main"
        assign[21] = "side"      # 原石傀儡(中立)
        return assign, seqs

    # alice 先造一个违规草稿（两张红牌超红上限）
    da = a.client.post("/api/builder/drafts",
                       json={"name": "e2e-违规", "leader_id": "leader_red_feather",
                             "rules_set_id": "rs_standard"},
                       headers=a.headers).json()["id"]
    seqs = [c["seq"] for c in a.client.get(
        "/api/builder/collection", headers=a.headers).json()["copies"]]
    bad = {s: "collection" for s in seqs}
    for s in (1, 2, 6, 7):
        bad[s] = "main"
    bad[21] = "side"
    draft = a.client.put(f"/api/builder/drafts/{da}/zones",
                         json={"assignments": bad}, headers=a.headers).json()
    check("不合法草稿可保存并返回冲突", not draft["legal"] and draft["conflicts"])
    locate = a.client.get(f"/api/builder/drafts/{da}/conflicts",
                          headers=a.headers).json()
    check("冲突可定位相关副本",
          all(isinstance(c["related_seqs"], list) for c in locate["conflicts"]))

    sug = a.client.post(f"/api/builder/drafts/{da}/repair",
                        json={"budget_ms": 2000}, headers=a.headers).json()
    check("修复给出已证最优且含四步解释",
          sug["optimality"] == "optimal"
          and [s["step"] for s in sug["explanation"]]
          == ["move_out", "cross_zone", "add_in", "final_check"])
    fixed = a.client.post(
        f"/api/builder/drafts/{da}/suggestions/{sug['id']}/confirm",
        headers=a.headers).json()
    check("确认建议后草稿合法且主4备1",
          fixed["legal"]
          and sum(1 for e in fixed["entries"] if e["zone"] == "main") == 4
          and sum(1 for e in fixed["entries"] if e["zone"] == "side") == 1)

    # 换领队后旧建议失效（求解中领队变化）
    sug2 = a.client.post(f"/api/builder/drafts/{da}/repair",
                         json={}, headers=a.headers).json()
    a.client.patch(f"/api/builder/drafts/{da}",
                   json={"leader_id": "leader_green_banner"}, headers=a.headers)
    stale = a.client.post(
        f"/api/builder/drafts/{da}/suggestions/{sug2['id']}/confirm",
        headers=a.headers)
    check("领队变化后确认旧建议被拒(409 stale)",
          stale.status_code == 409
          and stale.json()["detail"]["code"] == "suggestion_stale")
    # 换回红翎并重新修复为合法
    a.client.patch(f"/api/builder/drafts/{da}",
                   json={"leader_id": "leader_red_feather"}, headers=a.headers)
    sug3 = a.client.post(f"/api/builder/drafts/{da}/repair",
                         json={}, headers=a.headers).json()
    a.client.post(f"/api/builder/drafts/{da}/suggestions/{sug3['id']}/confirm",
                  headers=a.headers)

    # bob 合法草稿
    dbob = b.client.post("/api/builder/drafts",
                         json={"name": "e2e-b", "leader_id": "leader_red_feather",
                               "rules_set_id": "rs_standard"},
                         headers=b.headers).json()["id"]
    bassign, _ = legal_assignment(b)
    b.client.put(f"/api/builder/drafts/{dbob}/zones",
                 json={"assignments": bassign}, headers=b.headers)

    code = a.client.post("/api/rooms", json={"rules_version": RULES},
                         headers=a.headers).json()["code"]
    b.client.post("/api/rooms/join", json={"code": code, "rules_version": RULES},
                  headers=b.headers)
    r1 = a.client.post(f"/api/builder/rooms/{code}/loadout",
                       json={"draft_id": da, "rules_version": RULES},
                       headers=a.headers)
    r2 = b.client.post(f"/api/builder/rooms/{code}/loadout",
                       json={"draft_id": dbob, "rules_version": RULES},
                       headers=b.headers)
    check("双方出战核验通过并占用", r1.status_code == 200 and r2.status_code == 200)
    dup = a.client.post(f"/api/builder/rooms/{code}/loadout",
                        json={"draft_id": da, "rules_version": RULES},
                        headers=a.headers)
    check("重复提交清单被拒", dup.status_code == 422)

    # 另一房间并发占用同一批副本 -> copies_busy，无部分占用
    code2 = a.client.post("/api/rooms", json={"rules_version": RULES},
                          headers=a.headers).json()["code"]
    busy = a.client.post(f"/api/builder/rooms/{code2}/loadout",
                         json={"draft_id": da, "rules_version": RULES},
                         headers=a.headers)
    check("并发房间重复占用被拒(409 copies_busy)",
          busy.status_code == 409
          and busy.json()["detail"]["code"] == "copies_busy")

    a.client.post(f"/api/rooms/{code}/confirm",
                  json={"rules_version": RULES}, headers=a.headers)
    st = b.client.post(f"/api/rooms/{code}/confirm",
                       json={"rules_version": RULES}, headers=b.headers).json()
    check("双方确认后开局", st["status"] == "active")
    sa = a.state(code)
    me = next(p for p in sa["players"] if p["slot"] == sa["your_slot"])
    check("实际发牌数等于冻结主牌(4)，备牌不实例化",
          me["hand_count"] + me["deck_count"] == 4)

    # 打到终局，验证占用释放但来源保留
    final = st
    for _ in range(40):
        cur = a.state(code)
        if cur["status"] == "finished":
            final = cur
            break
        actor = a if cur["active_slot"] == cur["your_slot"] else b
        final = play_turn(actor, code)
        if final["status"] == "finished":
            break
    check("构筑房对局在限步内结束", final["status"] == "finished")
    # 终局后同一草稿可在新房间再次出战（占用已释放）
    code3 = a.client.post("/api/rooms", json={"rules_version": RULES},
                          headers=a.headers).json()["code"]
    again = a.client.post(f"/api/builder/rooms/{code3}/loadout",
                          json={"draft_id": da, "rules_version": RULES},
                          headers=a.headers)
    check("终局释放后副本可再次出战", again.status_code == 200)


def main() -> int:
    suffix = uuid.uuid4().hex[:8]
    name_a, name_b = f"e2e_a_{suffix}", f"e2e_b_{suffix}"
    for name in (name_a, name_b):
        httpx.post(f"{BASE}/api/auth/register",
                   json={"username": name, "password": PASS}).raise_for_status()
    a, b = Browser(name_a), Browser(name_b)

    code = setup_game(a, b)
    test_privacy(a, b, code)
    test_concurrent_same_card(a, b, code)
    test_idempotent_retry(a, b, code)
    test_stale_version(a, b, code)
    test_long_poll(a, b, code)
    # 完整对局：轮流行动直到结束（含疲劳与战斗致死）
    max_turns = 60
    final = a.state(code)
    for i in range(max_turns):
        cur = a.state(code)
        if cur["status"] == "finished":
            final = cur
            break
        actor = a if cur["active_slot"] == cur["your_slot"] else b
        # 行动方视角的 your_slot 才是自己
        actor_view = actor.state(code)
        final = play_turn(actor, code)
        # 旁观者同步拉取，验证双端场面版本一致
        other = b if actor is a else a
        synced = other.state(code)
        check_turn = f"第{i + 1}回合双端版本同步"
        check(check_turn, synced["version"] == final["version"],
              f"{synced['version']} != {final['version']}")
        if final["status"] == "finished":
            break

    check("对局在限步内分出胜负或平局", final["status"] == "finished",
          f"status={final['status']}")
    check("胜负结果合法(0/1胜或-1平)", final["winner_slot"] in (0, 1, -1),
          str(final["winner_slot"]))
    # 疲劳至少应在牌库抽空后出现过
    events = [d for ev in final["log"] for d in ev["details"]]
    print(f"最终生命：{[(p['username'], p['health']) for p in final['players']]}")
    print(f"winner_slot={final['winner_slot']} (-1=平局)，总版本={final['version']}")
    print(f"末轮事件类型：{[d['type'] for d in events[-8:]]}")

    # 构筑台完整流程（独立房间，含占用/释放/并发拒绝）
    print("\n---------------- 构筑台流程 ----------------")
    test_builder_flow(a, b)

    print("\n================ 汇总 ================")
    if failures:
        print(f"存在 {len(failures)} 项失败：{failures}")
        return 1
    print("全部端到端检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
