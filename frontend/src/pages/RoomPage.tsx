import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import type { RoomOut } from "../types";

const RULES_VERSION = "1.0.0";

export default function RoomPage() {
  const { code = "" } = useParams();
  const navigate = useNavigate();
  const [room, setRoom] = useState<RoomOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const timer = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    try {
      const r = await api.getRoom(code);
      setRoom(r);
      if (r.status === "active") {
        navigate(`/games/${code}`, { replace: true });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法获取房间");
    }
  }, [code, navigate]);

  useEffect(() => {
    refresh();
    timer.current = window.setInterval(refresh, 1000);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
  }, [refresh]);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.confirmRoom(code, RULES_VERSION);
      setRoom(r);
      if (r.status === "active") navigate(`/games/${code}`, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "确认失败");
    } finally {
      setBusy(false);
    }
  }

  const iAmHost = room?.your_slot === 0;
  const iConfirmed = iAmHost ? room?.host_confirmed : room?.guest_confirmed;

  return (
    <div className="center-page">
      <div className="card-panel room-panel">
        <h1>房间 {code}</h1>
        <p className="muted">
          规则版：<strong>{room?.rules_version ?? RULES_VERSION}</strong>
          （双方必须确认同一规则版才开局）
        </p>

        <div className="player-row">
          <PlayerChip
            title="房主"
            name={room?.host ?? "—"}
            confirmed={!!room?.host_confirmed}
          />
          <span className="vs">VS</span>
          <PlayerChip
            title="客方"
            name={room?.guest ?? "等待加入…"}
            confirmed={!!room?.guest_confirmed}
          />
        </div>

        {error && <div className="error-banner">{error}</div>}

        <button
          className="primary big"
          onClick={confirm}
          disabled={busy || iConfirmed || !room?.guest}
          title={!room?.guest ? "等待对手加入" : undefined}
        >
          {iConfirmed ? "已确认，等待对方…" : "确认规则版并准备开局"}
        </button>

        <p className="muted small">
          把房间码 <strong>{code}</strong> 发给对手，让其在大厅加入。开局后每人生命 6、
          手牌 3，先手随机。
        </p>
      </div>
    </div>
  );
}

function PlayerChip({
  title,
  name,
  confirmed,
}: {
  title: string;
  name: string;
  confirmed: boolean;
}) {
  return (
    <div className={`player-chip ${confirmed ? "ready" : ""}`}>
      <div className="muted small">{title}</div>
      <div className="player-name">{name}</div>
      <div className={`confirm-flag ${confirmed ? "ok" : "pending"}`}>
        {confirmed ? "✓ 已确认" : "未确认"}
      </div>
    </div>
  );
}
