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
