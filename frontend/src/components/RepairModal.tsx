import type { RepairSuggestion, ExplanationStep } from "../types";

const ZONE_LABEL: Record<string, string> = {
  collection: "收藏",
  main: "主牌",
  side: "备牌",
};

/**
 * 修复建议页：逐步解释移出、跨区、补入与最终规则核验。
 * 确认前原稿保留不动；预算结束只标候选/未证最优，不宣称无解。
 */
export default function RepairModal({
  suggestion,
  busy,
  onConfirm,
  onClose,
}: {
  suggestion: RepairSuggestion;
  busy: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const infeasible = suggestion.optimality === "infeasible";
  const budgetCut =
    suggestion.optimality === "candidate" ||
    suggestion.optimality === "budget_exhausted";

  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal repair-modal" onClick={(e) => e.stopPropagation()}>
        <h2>最小改动修复建议</h2>

        <div className={`repair-status ${suggestion.optimality}`}>
          {infeasible && (
            <span>
              已证无解：在当前锁定与领队限制下，可用收藏内不存在合法分配
            </span>
          )}
          {suggestion.optimality === "optimal" && (
            <span>
              ✅ 已证最优：总改动 <strong>{suggestion.total_changes}</strong> 次，
              新入副本稀有度总和 <strong>{suggestion.added_rarity_sum}</strong>
            </span>
          )}
          {budgetCut && (
            <span>
              ⏳ 预算结束（{suggestion.elapsed_ms}ms）：仅有可行候选，
              <strong>未证明最优</strong>，不能据此断言无解
            </span>
          )}
        </div>

        {!infeasible && suggestion.assignment && (
          <div className="repair-metrics">
            <span>总改动 {suggestion.total_changes}</span>
            <span>新入稀有度 {suggestion.added_rarity_sum}</span>
            <span>求解耗时 {suggestion.elapsed_ms}ms</span>
          </div>
        )}

        <div className="repair-steps">
          {suggestion.explanation.map((step: ExplanationStep) => (
            <div key={step.step} className="repair-step">
              <h3>{step.title}</h3>
              {step.items && step.items.length === 0 && (
                <p className="muted small">（本步无需调整）</p>
              )}
              {step.items && step.items.length > 0 && (
                <ul className="repair-items">
                  {step.items.map((it) => (
                    <li key={it.seq}>
                      <strong>
                        #{it.seq} {it.name}
                      </strong>
                      ：{ZONE_LABEL[it.from_zone]} → {ZONE_LABEL[it.to_zone]}
                      {step.step === "add_in" && (
                        <span className="rarity-tag"> 稀有度 {it.rarity}</span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              {step.step === "add_in" && step.rarity_sum !== undefined && (
                <p className="muted small">
                  本步新入副本稀有度总和：{step.rarity_sum}
                </p>
              )}
              {step.step === "final_check" && (
                <div className="final-check">
                  <p className={step.legal ? "ok-text" : "err-text"}>
                    {step.legal
                      ? "全部规则核验通过（张数/同名/类别上限/领队允许/条件规则）"
                      : "仍存在冲突，不可应用"}
                  </p>
                  {step.summary && (
                    <pre className="check-summary">
                      {JSON.stringify(step.summary, null, 2)}
                    </pre>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>

        <div className="repair-actions">
          <button className="secondary" onClick={onClose} disabled={busy}>
            保留原稿
          </button>
          {!infeasible && suggestion.assignment && (
            <button className="primary" onClick={onConfirm} disabled={busy}>
              {busy ? "应用中…" : "应用此分配（确认前原稿不变）"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
