import type { HandCard } from "../types";

export default function CardView({
  card,
  disabled,
  selected,
  onClick,
}: {
  card: HandCard;
  disabled: boolean;
  selected: boolean;
  onClick: () => void;
}) {
  const unaffordable = disabled;
  return (
    <button
      className={`card hand-card ${card.kind} ${selected ? "selected" : ""} ${
        unaffordable ? "unaffordable" : ""
      }`}
      onClick={onClick}
      disabled={disabled}
      title={card.kind === "unit" ? card.name : `${card.name}：${card.damage} 点伤害`}
    >
      <div className="card-cost">{card.cost}</div>
      <div className="card-name">{card.name}</div>
      <div className="card-kind">
        {card.kind === "unit" ? "单位" : "法术"}
        {card.guard ? " · 守卫" : ""}
      </div>
      <div className="card-stats">
        {card.kind === "unit" ? (
          <span>
            {card.attack}/{card.health}
          </span>
        ) : (
          <span>伤 {card.damage}</span>
        )}
      </div>
    </button>
  );
}
