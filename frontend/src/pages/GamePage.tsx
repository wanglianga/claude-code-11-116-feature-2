import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import {
  ApiError,
  api,
  conflictDetail,
  newRequestId,
  ruleDetail,
} from "../api";
import type { ActionInput, BoardUnit, GameState, HandCard } from "../types";
import CardView from "../components/CardView";
import UnitView from "../components/UnitView";
import PlayerPanel from "../components/PlayerPanel";

type Selection =
  | { kind: "spell"; card: HandCard }
  | { kind: "attacker"; unit: BoardUnit }
  | null;

const NETWORK_RETRIES = 2;

export default function GamePage() {
  const { code = "" } = useParams();
  const navigate = useNavigate();
  const [state, setState] = useState<GameState | null>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [banner, setBanner] = useState<{ level: "info" | "error"; text: string } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const stateRef = useRef<GameState | null>(null);
  const stopPoll = useRef(false);
  stateRef.current = state;

  // ------------------------------------------------------------ 初次加载 + 长轮询
  const loadInitial = useCallback(async () => {
    try {
      const s = await api.getState(code);
      setState(s);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        navigate("/login");
        return;
      }
      setBanner({ level: "error", text: "加载局面失败，将重试…" });
    }
  }, [code, navigate]);

  useEffect(() => {
    stopPoll.current = false;
    loadInitial();

    let timer: number | undefined;
    const poll = async () => {
      const current = stateRef.current;
      if (!current || stopPoll.current) return;
      try {
        const next = await api.pollState(code, current.version);
        if (!stopPoll.current) setState(next);
      } catch {
        // 网络抖动：短暂等待后由下一轮重新发起
      } finally {
        if (!stopPoll.current) timer = window.setTimeout(poll, 800);
      }
    };
    timer = window.setTimeout(poll, 600);
    return () => {
      stopPoll.current = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [code, loadInitial]);

  // ------------------------------------------------------------ 动作提交
  const submit = useCallback(
    async (action: Omit<ActionInput, "request_id" | "expected_version">) => {
      const current = stateRef.current;
      if (!current) return;
      setBusy(true);
      setBanner(null);
      // 一个用户意图只生成一次 request_id；网络重试复用它，服务端幂等去重
      const requestId = newRequestId();
      const payload: ActionInput = {
        ...action,
        request_id: requestId,
        expected_version: current.version,
      };

      for (let attempt = 0; attempt <= NETWORK_RETRIES; attempt++) {
        try {
          const next = await api.submitAction(code, payload);
          setState(next);
          setSelection(null);
          setBusy(false);
          return;
        } catch (err) {
          const conflict = conflictDetail(err);
          if (conflict) {
            // 过期意图：服务端拒绝并返回新局面；不替玩家改目标，清空选择由其重新决策
            setState(conflict.current_state);
            setSelection(null);
            setBanner({
              level: "info",
              text: "局面已被其他操作更新，已为你刷新（你的目标未被改动，请重新操作）",
            });
            setBusy(false);
            return;
          }
          const rule = ruleDetail(err);
          if (rule) {
            // 非法操作不耗资源，版本不变，保留局面供玩家调整
            setBanner({ level: "error", text: `操作被拒绝：${rule.message}` });
            setBusy(false);
            return;
          }
          // 网络层错误：用同一 request_id 重试（丢回复场景）
          if (attempt < NETWORK_RETRIES) {
            await new Promise((r) => setTimeout(r, 400 * (attempt + 1)));
            continue;
          }
          setBanner({
            level: "error",
            text: "网络异常且重试失败，请检查连接后刷新页面（动作已带请求号，不会重复生效）",
          });
        }
      }
      setBusy(false);
    },
    [code],
  );

  // ------------------------------------------------------------ 派生数据
  const mySlot = state?.your_slot ?? 0;
  const foeSlot = 1 - mySlot;
  const me = state?.players[mySlot];
  const foe = state?.players[foeSlot];
  const myTurn = state?.status === "active" && state.active_slot === mySlot;
  const foeGuards = useMemo(
    () => (foe ? foe.board.filter((u) => u.guard) : []),
    [foe],
  );

  const isTargetable = useCallback(
    (unit: BoardUnit) => {
      if (!selection || unit.owner_slot !== foeSlot) return false;
      if (foeGuards.length > 0) return foeGuards.some((g) => g.uid === unit.uid);
      return true;
    },
    [selection, foeGuards, foeSlot],
  );

  const heroTargetable =
    !!selection && foeGuards.length === 0 && state?.status === "active";

  // ------------------------------------------------------------ 交互处理
  function onClickHand(card: HandCard) {
    if (!myTurn || busy || !me) return;
    if (me.energy < card.cost) {
      setBanner({ level: "error", text: "能量不足，无法打出该卡牌" });
      return;
    }
    if (card.kind === "unit") {
      // 单位无需选目标，直接提交
      void submit({ action_type: "play_card", card_uid: card.uid });
    } else {
      setSelection(
        selection?.kind === "spell" && selection.card.uid === card.uid
          ? null
          : { kind: "spell", card },
      );
    }
  }

  function onClickMyUnit(unit: BoardUnit) {
    if (!myTurn || busy) return;
    if (!unit.can_attack || unit.attacks_used > 0) {
      setBanner({ level: "error", text: "该单位本回合不能攻击（登场回合或已攻击）" });
      return;
    }
    setSelection(
      selection?.kind === "attacker" && selection.unit.uid === unit.uid
        ? null
        : { kind: "attacker", unit },
    );
  }

  function onClickEnemyTarget(target: { type: "hero" } | { type: "unit"; uid: string }) {
    if (!selection || busy) return;
    if (target.type === "hero" && foeGuards.length > 0) {
      setBanner({ level: "error", text: "敌方有守卫在场，只能选择守卫" });
      return;
    }
    if (selection.kind === "spell") {
      void submit({
        action_type: "play_card",
        card_uid: selection.card.uid,
        target_type: target.type,
        target_uid: target.type === "unit" ? target.uid : null,
      });
    } else {
      void submit({
        action_type: "attack",
        card_uid: selection.unit.uid,
        target_type: target.type,
        target_uid: target.type === "unit" ? target.uid : null,
      });
    }
  }

  if (!state || !me || !foe) {
    return <div className="center-page">正在连接对局并恢复场面…</div>;
  }

  const finished = state.status === "finished";

  return (
    <div className="game-page">
      <header className="game-head">
        <div>
          房间 {state.code} · 规则版 {state.rules_version} · 第 {state.turn_number} 回合 ·
          局面版本 v{state.version}
        </div>
        <div className="muted small">
          {finished ? "对局已结束" : myTurn ? "轮到你行动" : `等待 ${foe.username} 行动`}
        </div>
      </header>

      {banner && (
        <div className={`banner ${banner.level}`} onClick={() => setBanner(null)}>
          {banner.text}
        </div>
      )}

      {/* 对方区域 */}
      <section className="side foe-side">
        <PlayerPanel
          player={foe}
          isMe={false}
          active={state.active_slot === foeSlot}
          targetable={heroTargetable}
          onHeroClick={
            heroTargetable ? () => onClickEnemyTarget({ type: "hero" }) : undefined
          }
        />
        <div className="board">
          {foe.board.map((u) => (
            <UnitView
              key={u.uid}
              unit={u}
              mine={false}
              canAct={false}
              targetable={isTargetable(u)}
              selected={false}
              onClick={
                isTargetable(u)
                  ? () => onClickEnemyTarget({ type: "unit", uid: u.uid })
                  : undefined
              }
            />
          ))}
          {foe.board.length === 0 && <div className="empty-board">敌方场上无单位</div>}
        </div>
      </section>

      {/* 己方区域 */}
      <section className="side me-side">
        <div className="board">
          {me.board.map((u) => (
            <UnitView
              key={u.uid}
              unit={u}
              mine
              canAct={myTurn && u.can_attack && u.attacks_used === 0}
              targetable={false}
              selected={selection?.kind === "attacker" && selection.unit.uid === u.uid}
              onClick={myTurn ? () => onClickMyUnit(u) : undefined}
            />
          ))}
          {me.board.length === 0 && <div className="empty-board">你的场上没有单位</div>}
        </div>
        <PlayerPanel
          player={me}
          isMe
          active={state.active_slot === mySlot}
          targetable={false}
        />
        <div className="hand-row">
          {me.hand?.map((card) => (
            <CardView
              key={card.uid}
              card={card}
              disabled={!myTurn || busy || me.energy < card.cost}
              selected={selection?.kind === "spell" && selection.card.uid === card.uid}
              onClick={() => onClickHand(card)}
            />
          ))}
        </div>
      </section>

      <footer className="action-bar">
        <button
          className="secondary"
          onClick={() => setSelection(null)}
          disabled={!selection || busy}
        >
          取消选择
        </button>
        <button
          className="primary"
          onClick={() => void submit({ action_type: "end_turn" })}
          disabled={!myTurn || busy || finished}
        >
          结束回合
        </button>
        {selection && (
          <span className="muted small">
            {selection.kind === "spell"
              ? `已选法术「${selection.card.name}」，请选择敌方目标${
                  foeGuards.length ? "（守卫强制）" : ""
                }`
              : `已选进攻单位「${selection.unit.name}」，请选择攻击目标${
                  foeGuards.length ? "（守卫强制）" : ""
                }`}
          </span>
        )}
      </footer>

      <aside className="log-panel">
        <h3>战报</h3>
        <ul>
          {state.log
            .flatMap((ev) => ev.details.map((d) => ({ v: ev.version, d })))
            .slice(-30)
            .map((item, i) => (
              <li key={`${item.v}-${i}`}>{formatEvent(item.d)}</li>
            ))}
        </ul>
      </aside>

      {finished && (
        <div className="modal-mask">
          <div className="modal card-panel">
            <h2>
              {state.winner_slot === -1
                ? "平局"
                : state.winner_slot === mySlot
                  ? "你赢了！"
                  : "你输了"}
            </h2>
            <p className="muted">
              {state.winner_slot === -1
                ? "同一次结算中双方主角同时归零。"
                : `胜方：${state.players[state.winner_slot ?? 0].username}`}
            </p>
            <button className="primary" onClick={() => navigate("/")}>
              返回大厅
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function formatEvent(detail: Record<string, unknown>): string {
  const t = String(detail.type ?? "");
  switch (t) {
    case "game_started":
      return `对局开始，${Number(detail.first_player_slot) === 0 ? "房主" : "客方"}先手`;
    case "draw":
      return `玩家${Number(detail.slot) + 1} 抽了一张牌`;
    case "fatigue":
      return `玩家${Number(detail.slot) + 1} 牌堆已空，疲劳失去 ${detail.amount} 点生命`;
    case "play_card":
      return `玩家${Number(detail.slot) + 1} 打出「${detail.name}」（费用 ${detail.cost}）`;
    case "unit_summoned":
      return detail.guard ? "守卫单位登场" : "单位登场（登场回合禁攻）";
    case "attack":
      return detail.target_type === "hero"
        ? "单位向敌方主角发起攻击"
        : "单位向敌方单位发起互击";
    case "clash":
      return `互击：目标受 ${detail.target_damage}，进攻方受 ${detail.attacker_damage}`;
    case "hero_damage":
      return `玩家${Number(detail.slot) + 1} 的主角受到 ${detail.amount} 点伤害`;
    case "unit_damage":
      return `单位受到 ${detail.amount} 点伤害，剩余生命 ${detail.health}`;
    case "unit_died":
      return `「${detail.card_id}」被移入墓地`;
    case "end_turn":
      return `玩家${Number(detail.slot) + 1} 结束回合`;
    case "turn_start":
      return `玩家${Number(detail.slot) + 1} 的回合开始：能量回满并抽牌`;
    case "game_over":
      return `对局结束，玩家${Number(detail.winner_slot) + 1} 获胜`;
    case "game_draw":
      return "同次双零，对局平局";
    default:
      return t;
  }
}
