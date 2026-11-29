// 与后端 schemas 对齐的前端类型定义

export interface TokenOut {
  token: string;
  user_id: number;
  username: string;
}

export interface RoomOut {
  code: string;
  rules_version: string;
  status: string;
  host: string;
  guest: string | null;
  host_confirmed: boolean;
  guest_confirmed: boolean;
  host_loadout_committed: boolean;
  guest_loadout_committed: boolean;
  your_slot: number | null;
}

export interface HandCard {
  uid: string;
  card_id: string;
  name: string;
  kind: "unit" | "spell";
  cost: number;
  attack: number | null;
  health: number | null;
  guard: boolean;
  damage: number | null;
  zone_index: number;
}

export interface BoardUnit {
  uid: string;
  card_id: string;
  name: string;
  owner_slot: number;
  attack: number;
  current_health: number;
  max_health: number;
  guard: boolean;
  can_attack: boolean;
  attacks_used: number;
  zone_index: number;
}

export interface GraveyardCard {
  uid: string;
  card_id: string;
  name: string;
  kind: string;
}

export interface PlayerView {
  slot: number;
  username: string;
  health: number;
  energy: number;
  deck_count: number;
  hand_count: number;
  board: BoardUnit[];
  graveyard: GraveyardCard[];
  confirmed: boolean;
  hand: HandCard[] | null;
}

export interface LogEvent {
  version: number;
  details: Array<Record<string, unknown>>;
}

export interface GameState {
  code: string;
  rules_version: string;
  status: string;
  version: number;
  turn_number: number;
  active_slot: number | null;
  first_player_slot: number | null;
  your_slot: number;
  winner_slot: number | null;
  players: PlayerView[];
  log: LogEvent[];
  server_time: string;
}

export interface ActionInput {
  request_id: string;
  expected_version: number;
  action_type: "play_card" | "attack" | "end_turn";
  card_uid?: string | null;
  target_type?: "hero" | "unit" | null;
  target_uid?: string | null;
}

// 409 响应 detail 结构
export interface VersionConflictDetail {
  code: "version_conflict";
  message: string;
  current_state: GameState;
}

export interface RuleErrorDetail {
  code: string;
  message: string;
}

// ---------- 构筑台 ----------
export type BuilderZone = "collection" | "main" | "side";

export interface LeaderInfo {
  leader_id: string;
  name: string;
  allowed_categories: string[];
  text: string;
}

export interface ConditionInfo {
  if_category: string;
  then_category: string;
  k: number;
}

export interface RuleSetInfo {
  rules_set_id: string;
  name: string;
  main_size: number;
  side_size: number;
  same_name_limit: number;
  main_category_caps: Record<string, number>;
  conditions: ConditionInfo[];
}

export interface BuilderMeta {
  rules_version: string;
  categories: { code: string; label: string }[];
  leaders: LeaderInfo[];
  rule_sets: RuleSetInfo[];
}

export interface CollectibleCopy {
  seq: number;
  name: string;
  categories: string[];
  category_labels: string[];
  rarity: number;
  battle_card_id: string;
  collection_zone: BuilderZone;
  occupied_by_game: number | null;
}

export interface DraftEntry {
  seq: number;
  name: string;
  categories: string[];
  category_labels: string[];
  rarity: number;
  battle_card_id: string;
  zone: BuilderZone;
  locked: boolean;
  occupied_game_id: number | null;
}

export interface DraftConflict {
  code: string;
  message: string;
  related_seqs: number[];
  category: string | null;
  name: string | null;
}

export interface Draft {
  id: number;
  name: string;
  leader_id: string;
  leader_name: string;
  rules_set_id: string;
  rules_set_name: string;
  rules_version: string;
  updated_at: string | null;
  entries: DraftEntry[];
  conflicts: DraftConflict[];
  legal: boolean;
}

export interface DraftSummary {
  id: number;
  name: string;
  leader_id: string;
  rules_set_id: string;
  legal: boolean;
  updated_at: string | null;
}

export interface ExplanationItem {
  seq: number;
  name: string;
  from_zone: BuilderZone;
  to_zone: BuilderZone;
  rarity?: number;
  locked: boolean;
}

export interface ExplanationStep {
  step: "move_out" | "cross_zone" | "add_in" | "final_check";
  title: string;
  items?: ExplanationItem[];
  rarity_sum?: number;
  legal?: boolean;
  summary?: Record<string, unknown>;
  conflicts?: { code: string; message: string; related_seqs: number[] }[];
}

export interface RepairSuggestion {
  id: number;
  draft_id: number;
  leader_id: string;
  rules_set_id: string;
  status: string;
  optimality: "optimal" | "candidate" | "infeasible" | "budget_exhausted";
  proven_optimal: boolean;
  total_changes: number;
  added_rarity_sum: number;
  budget_ms: number;
  elapsed_ms: number;
  assignment: Record<string, BuilderZone>;
  explanation: ExplanationStep[];
}

export interface FrozenLoadout {
  committed: boolean;
  id?: number;
  game_id?: number;
  leader_id?: string;
  rules_set_id?: string;
  rules_version?: string;
  cards?: {
    seq: number;
    name: string;
    categories: string[];
    rarity: number;
    battle_card_id: string;
    zone: BuilderZone;
  }[];
  created_at?: string | null;
}
