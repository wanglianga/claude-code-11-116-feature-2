import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import type {
  BuilderMeta,
  BuilderZone,
  Draft,
  DraftConflict,
  DraftSummary,
  RepairSuggestion,
} from "../types";
import CollectibleCard from "../components/CollectibleCard";
import RepairModal from "../components/RepairModal";

const RULES_VERSION = "1.0.0";
const ZONES: BuilderZone[] = ["collection", "main", "side"];
const ZONE_TITLE: Record<BuilderZone, string> = {
  collection: "收藏区（主备之外）",
  main: "主牌",
  side: "备牌",
};

export default function BuilderPage() {
  const navigate = useNavigate();
  const [meta, setMeta] = useState<BuilderMeta | null>(null);
  const [drafts, setDrafts] = useState<DraftSummary[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [highlight, setHighlight] = useState<Set<number>>(new Set());
  const [suggestion, setSuggestion] = useState<RepairSuggestion | null>(null);
  const [roomCode, setRoomCode] = useState("");

  const refreshList = useCallback(async () => {
    const r = await api.listDrafts();
    setDrafts(r.drafts);
  }, []);

  useEffect(() => {
    api.builderMeta().then(setMeta).catch((e) => setError(String(e)));
    refreshList();
  }, [refreshList]);

  const openDraft = useCallback(async (id: number) => {
    setError(null);
    const d = await api.getDraft(id);
    setDraft(d);
    setHighlight(new Set());
    setSuggestion(null);
  }, []);

  const guard = async (fn: () => Promise<void>, okMsg?: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (okMsg) setInfo(okMsg);
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(false);
    }
  };

  const createDraft = async () => {
    if (!meta) return;
    const name = `草稿 ${new Date().toLocaleString("zh-CN", { hour12: false })}`;
    await guard(async () => {
      const d = await api.createDraft(
        name,
        meta.leaders[0].leader_id,
        meta.rule_sets[0].rules_set_id,
      );
      await refreshList();
      await openDraft(d.id);
    });
  };

  const changeLeader = (leaderId: string) =>
    guard(async () => {
      if (!draft) return;
      setDraft(await api.updateDraft(draft.id, { leader_id: leaderId }));
      setSuggestion(null); // 领队变化后旧建议失效
    }, "已更换领队，原牌组与锁定保留，请重新生成修复建议");

  const changeRuleSet = (rulesSetId: string) =>
    guard(async () => {
      if (!draft) return;
      setDraft(await api.updateDraft(draft.id, { rules_set_id: rulesSetId }));
      setSuggestion(null);
    }, "已更换规则集，原牌组与锁定保留");

  const onDrop = (zone: BuilderZone, seq: number | null) =>
    guard(async () => {
      if (!draft || seq === null) return;
      setDraft(await api.moveCopy(draft.id, seq, zone));
    });

  const toggleLock = (seq: number, locked: boolean) =>
    guard(async () => {
      if (!draft) return;
      setDraft(await api.setLock(draft.id, seq, locked));
    });

  const saveAll = () =>
    guard(async () => {
      if (!draft) return;
      // 即便不合法也允许整体保存
      const assignments: Record<number, string> = {};
      for (const e of draft.entries) assignments[e.seq] = e.zone;
      setDraft(await api.replaceZones(draft.id, assignments));
    }, "草稿已保存（允许不合法）");

  const runRepair = () =>
    guard(async () => {
      if (!draft) return;
      const sug = await api.repair(draft.id);
      setSuggestion(sug);
    });

  const confirmSuggestion = () =>
    guard(async () => {
      if (!draft || !suggestion) return;
      const d = await api.confirmSuggestion(draft.id, suggestion.id);
      setDraft(d);
      setSuggestion(null);
      setInfo("已应用最小改动修复，草稿现在合法");
      refreshList();
    });

  const commitLoadout = () =>
    guard(async () => {
      if (!draft) return;
      const code = roomCode.trim().toUpperCase();
      if (!code) {
        setError("请先输入要出战的房间码");
        return;
      }
      await api.commitLoadout(code, draft.id, RULES_VERSION);
      setInfo(`已向房间 ${code} 提交并锁定出战清单，副本已占用`);
      await openDraft(draft.id);
    });

  const ruleSet = useMemo(
    () => meta?.rule_sets.find((r) => r.rules_set_id === draft?.rules_set_id),
    [meta, draft],
  );

  if (!meta) {
    return <div className="center-page">正在加载构筑台…</div>;
  }

  return (
    <div className="builder-page">
      <header className="builder-topbar">
        <h1>构筑台</h1>
        <div className="topbar-actions">
          <button className="secondary" onClick={() => navigate("/")}>
            返回大厅
          </button>
          <button className="primary" onClick={createDraft} disabled={busy}>
            新建草稿
          </button>
        </div>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {info && <div className="banner info">{info}</div>}

      {!draft ? (
        <DraftList drafts={drafts} onOpen={openDraft} />
      ) : (
        <div className="builder-workspace">
          <div className="builder-controls card-panel">
            <div className="control-group">
              <label>
                领队
                <select
                  value={draft.leader_id}
                  onChange={(e) => changeLeader(e.target.value)}
                >
                  {meta.leaders.map((l) => (
                    <option key={l.leader_id} value={l.leader_id}>
                      {l.name}（允许：
                      {l.allowed_categories.join("/")}）
                    </option>
                  ))}
                </select>
              </label>
              <label>
                规则集
                <select
                  value={draft.rules_set_id}
                  onChange={(e) => changeRuleSet(e.target.value)}
                >
                  {meta.rule_sets.map((r) => (
                    <option key={r.rules_set_id} value={r.rules_set_id}>
                      {r.name}（主 {r.main_size}/备 {r.side_size}/同名{" "}
                      {r.same_name_limit}）
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {ruleSet && (
              <div className="rules-hint muted small">
                主牌须 {ruleSet.main_size} 张、备牌 {ruleSet.side_size} 张；主备同名合计≤
                {ruleSet.same_name_limit}；类别上限
                {Object.entries(ruleSet.main_category_caps).map(([k, v]) => (
                  <span key={k} className="cap-chip">
                    {k}≤{v}
                  </span>
                ))}
                {ruleSet.conditions.map((c) => (
                  <span key={`${c.if_category}-${c.then_category}`} className="cap-chip">
                    含{c.if_category}→至少{c.k}张{c.then_category}
                  </span>
                ))}
              </div>
            )}
            <div className="control-actions">
              <button className="secondary" onClick={saveAll} disabled={busy}>
                保存草稿（可不合法）
              </button>
              <button className="primary" onClick={runRepair} disabled={busy}>
                生成最小改动修复
              </button>
              <span className={`legal-flag ${draft.legal ? "ok" : "bad"}`}>
                {draft.legal ? "✓ 当前合法" : `✗ ${draft.conflicts.length} 条冲突`}
              </span>
            </div>
          </div>

          <ConflictPanel
            conflicts={draft.conflicts}
            highlight={highlight}
            onLocate={(seqs) => setHighlight(new Set(seqs))}
            onClear={() => setHighlight(new Set())}
          />

          <div className="builder-zones">
            {ZONES.map((zone) => {
              const entries = draft.entries.filter((e) => e.zone === zone);
              const cap =
                zone === "main"
                  ? ruleSet?.main_size
                  : zone === "side"
                    ? ruleSet?.side_size
                    : undefined;
              return (
                <section
                  key={zone}
                  className={`zone-column zone-${zone}`}
                  onDragOver={(e) => e.preventDefault()}
                  onDrop={(e) => {
                    e.preventDefault();
                    const raw = e.dataTransfer.getData("text/plain");
                    const seq = Number(raw);
                    onDrop(zone, Number.isInteger(seq) && seq >= 1 ? seq : null);
                  }}
                >
                  <h2>
                    {ZONE_TITLE[zone]}
                    <span className="zone-count">
                      {entries.length}
                      {cap !== undefined ? `/${cap}` : ""}
                    </span>
                  </h2>
                  <div className="zone-cards">
                    {entries.length === 0 && (
                      <p className="muted small drop-hint">拖牌到这里</p>
                    )}
                    {entries.map((entry) => (
                      <CollectibleCard
                        key={entry.seq}
                        entry={entry}
                        highlighted={highlight.has(entry.seq)}
                        onToggleLock={toggleLock}
                        onDragStart={() => undefined}
                        onDragEnd={() => undefined}
                      />
                    ))}
                  </div>
                </section>
              );
            })}
          </div>

          <div className="commit-bar card-panel">
            <input
              value={roomCode}
              onChange={(e) => setRoomCode(e.target.value.toUpperCase())}
              placeholder="输入房间码后提交出战清单"
              maxLength={6}
              style={{ minWidth: 220 }}
            />
            <button className="primary" onClick={commitLoadout} disabled={busy}>
              正式出战（一次核验并占用副本）
            </button>
            <span className="muted small">
              全部规则核验通过才同时占用并锁定主备清单；失败不留部分占用
            </span>
          </div>
        </div>
      )}

      {suggestion && (
        <RepairModal
          suggestion={suggestion}
          busy={busy}
          onConfirm={confirmSuggestion}
          onClose={() => setSuggestion(null)}
        />
      )}
    </div>
  );
}

function DraftList({
  drafts,
  onOpen,
}: {
  drafts: DraftSummary[];
  onOpen: (id: number) => void;
}) {
  if (drafts.length === 0) {
    return (
      <div className="card-panel empty-drafts">
        <p className="muted">还没有草稿，点击右上角「新建草稿」开始构筑。</p>
      </div>
    );
  }
  return (
    <div className="draft-list">
      {drafts.map((d) => (
        <button
          key={d.id}
          className="card-panel draft-row"
          onClick={() => onOpen(d.id)}
        >
          <strong>{d.name}</strong>
          <span className="muted small">
            {d.leader_id} · {d.rules_set_id}
          </span>
          <span className={`legal-flag ${d.legal ? "ok" : "bad"}`}>
            {d.legal ? "合法" : "不合法"}
          </span>
        </button>
      ))}
    </div>
  );
}

function ConflictPanel({
  conflicts,
  highlight,
  onLocate,
  onClear,
}: {
  conflicts: DraftConflict[];
  highlight: Set<number>;
  onLocate: (seqs: number[]) => void;
  onClear: () => void;
}) {
  if (conflicts.length === 0) {
    return (
      <div className="conflict-panel ok-banner">
        ✓ 没有冲突，当前构筑满足全部规则
      </div>
    );
  }
  return (
    <div className="conflict-panel">
      <div className="conflict-head">
        <h2>冲突列表（点击定位相关副本）</h2>
        {highlight.size > 0 && (
          <button className="link-btn" onClick={onClear}>
            清除高亮（{highlight.size}）
          </button>
        )}
      </div>
      <ul>
        {conflicts.map((c, i) => (
          <li key={`${c.code}-${i}`}>
            <button className="conflict-item" onClick={() => onLocate(c.related_seqs)}>
              <span className="conflict-code">{c.code}</span>
              <span>{c.message}</span>
              <span className="muted small">
                相关副本：{c.related_seqs.length ? c.related_seqs.join(", ") : "无"}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
