import type { DraftEntry } from "../types";

const ZONE_LABEL: Record<string, string> = {
  collection: "收藏",
  main: "主牌",
  side: "备牌",
};

/**
 * 构筑台副本卡片：可拖拽跨区；锁定副本不可拖（必须留在当前区）。
 * 高亮态用于“从冲突定位相关副本”。
 */
export default function CollectibleCard({
  entry,
  highlighted,
  onToggleLock,
  onDragStart,
  onDragEnd,
}: {
  entry: DraftEntry;
  highlighted: boolean;
  onToggleLock: (seq: number, locked: boolean) => void;
  onDragStart: (seq: number) => void;
  onDragEnd: () => void;
}) {
  return (
    <div
      className={`builder-card cat-${entry.categories[0]} ${
        highlighted ? "highlight" : ""
      } ${entry.locked ? "locked" : ""} ${
        entry.occupied_game_id ? "occupied" : ""
      }`}
      draggable={!entry.locked}
      onDragStart={(e) => {
        if (entry.locked) {
          e.preventDefault();
          return;
        }
        e.dataTransfer.setData("text/plain", String(entry.seq));
        e.dataTransfer.effectAllowed = "move";
        onDragStart(entry.seq);
      }}
      onDragEnd={onDragEnd}
      title={
        entry.locked
          ? `已锁定在${ZONE_LABEL[entry.zone]}，不能移动`
          : "拖动到其他区"
      }
    >
      <div className="bc-head">
        <span className="bc-seq">#{entry.seq}</span>
        <span className="bc-rarity" title="稀有度代价">
          ◈{entry.rarity}
        </span>
      </div>
      <div className="bc-name">{entry.name}</div>
      <div className="bc-cats">
        {entry.category_labels.map((label) => (
          <span key={label} className="bc-cat">
            {label}
          </span>
        ))}
      </div>
      <div className="bc-foot">
        {entry.occupied_game_id && (
          <span className="bc-busy" title={`被对局 #${entry.occupied_game_id} 占用`}>
            占用中
          </span>
        )}
        <button
          className={`lock-btn ${entry.locked ? "is-locked" : ""}`}
          onClick={() => onToggleLock(entry.seq, !entry.locked)}
          title={entry.locked ? "取消锁定" : "锁定在当前区"}
        >
          {entry.locked ? "🔒 已锁定" : "🔓 锁定"}
        </button>
      </div>
    </div>
  );
}
