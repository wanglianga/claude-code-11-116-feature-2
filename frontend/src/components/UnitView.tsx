import type { BoardUnit } from "../types";

export default function UnitView({
  unit,
  mine,
  canAct,
  targetable,
  selected,
  onClick,
}: {
  unit: BoardUnit;
  mine: boolean;
  canAct: boolean;
  targetable: boolean;
  selected: boolean;
  onClick?: () => void;
}) {
  const sick = mine && !unit.can_attack;
  const classes = [
    "card",
    "board-unit",
    unit.guard ? "guard" : "",
    canAct ? "can-act" : "",
    targetable ? "targetable" : "",
    selected ? "selected" : "",
    sick ? "sick" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <button className={classes} onClick={onClick} disabled={!onClick}>
      {unit.guard && <div className="guard-badge">守卫</div>}
      <div className="card-name">{unit.name}</div>
      <div className="card-stats">
        <span className="atk">{unit.attack}</span>
        <span className={`hp ${unit.current_health < unit.max_health ? "hurt" : ""}`}>
          {unit.current_health}
        </span>
      </div>
      {sick && <div className="sick-badge">休整</div>}
      {canAct && <div className="act-badge">可攻击</div>}
    </button>
  );
}
