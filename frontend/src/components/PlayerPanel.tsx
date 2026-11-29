import type { PlayerView } from "../types";

export default function PlayerPanel({
  player,
  isMe,
  active,
  targetable,
  onHeroClick,
}: {
  player: PlayerView;
  isMe: boolean;
  active: boolean;
  targetable: boolean;
  onHeroClick?: () => void;
}) {
  return (
    <div className={`player-panel ${active ? "active" : ""} ${isMe ? "me" : "foe"}`}>
      <div className="hero-line">
        <button
          className={`hero ${targetable ? "targetable" : ""}`}
          onClick={onHeroClick}
          disabled={!onHeroClick}
          title={targetable ? "攻击/施法目标：主角" : undefined}
        >
          <span className="hero-name">{player.username}</span>
          <span className="hero-hp">❤ {player.health}</span>
        </button>
        <div className="resource-line">
          <span className="energy" title="能量">
            能量 {player.energy}/3
          </span>
          <span className="deck" title="牌库剩余（暗牌）">
            牌库 {player.deck_count}
          </span>
          <span className="hand-count" title="手牌数量（对手不可见牌面）">
            手牌 {player.hand_count}
          </span>
          <span className="gy-count" title="墓地">
            墓地 {player.graveyard.length}
          </span>
        </div>
      </div>
      {!isMe && (
        <div className="opponent-hand" aria-label="对手手牌（仅数量可见）">
          {Array.from({ length: player.hand_count }).map((_, i) => (
            <span key={i} className="card-back" />
          ))}
        </div>
      )}
    </div>
  );
}
