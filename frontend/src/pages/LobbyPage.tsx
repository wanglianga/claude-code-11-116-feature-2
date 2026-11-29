import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { api } from "../api";

const RULES_VERSION = "1.0.0";

export default function LobbyPage() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [joinCode, setJoinCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const openBuilder = () => navigate("/builder");

  async function createRoom() {
    setBusy(true);
    setError(null);
    try {
      const room = await api.createRoom(RULES_VERSION);
      navigate(`/rooms/${room.code}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "建房失败");
    } finally {
      setBusy(false);
    }
  }

  async function joinRoom(e: FormEvent) {
    e.preventDefault();
    const code = joinCode.trim().toUpperCase();
    if (!code) return;
    setBusy(true);
    setError(null);
    try {
      await api.joinRoom(code, RULES_VERSION);
      navigate(`/rooms/${code}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加入失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="center-page">
      <div className="card-panel lobby">
        <header className="lobby-head">
          <h1>对战大厅</h1>
          <div className="muted">
            当前玩家：<strong>{user?.username}</strong>
            <button className="link-btn" onClick={logout}>
              退出登录
            </button>
          </div>
        </header>

        <button className="primary big" onClick={createRoom} disabled={busy}>
          创建房间（房主）
        </button>

        <button className="secondary big" onClick={openBuilder} disabled={busy}>
          进入构筑台（收藏 / 主牌 / 备牌 / 最小改动修复）
        </button>

        <form className="join-form" onSubmit={joinRoom}>
          <input
            value={joinCode}
            onChange={(e) => setJoinCode(e.target.value.toUpperCase())}
            placeholder="输入 6 位房间码"
            maxLength={6}
          />
          <button className="secondary" disabled={busy}>
            加入房间
          </button>
        </form>

        {error && <div className="error-banner">{error}</div>}

        <section className="rules-summary">
          <h2>规则版 {RULES_VERSION} 摘要</h2>
          <ul>
            <li>每人生命 6、起手手牌 3；自己回合初能量回 3 并抽 1 张</li>
            <li>空牌堆不能抽牌时改为失去 1 点生命（疲劳）</li>
            <li>单位有费用/攻/血，法术有费用/伤害；能量不足不能出牌</li>
            <li>单位登场回合禁攻，之后每回合最多攻击一次</li>
            <li>敌方守卫在场时只能选守卫为目标，否则可打敌单位或主角</li>
            <li>互击同时伤害、统一移亡；主角生命 ≤0 结束，同次双零为平</li>
          </ul>
        </section>
      </div>
    </div>
  );
}
