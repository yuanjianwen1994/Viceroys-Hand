"""Typed dataclasses for unified game telemetry and advisor output."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class SpeciesState:
    name: str
    population: int = 0
    idle: int = 0
    homeless: int = 0
    current_resolve: float = 0.0
    target_resolve: float = 0.0
    min_resolve_for_rep: int = 30
    reputation_gained: float = 0.0
    leaving_progress: float = 0.0
    leaving_time_left: float = 0.0
    is_leaving: bool = False
    will_leave: bool = False
    can_be_favored: bool = True
    needs_impact: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class HostilityState:
    points: int = 0
    level: int = 0
    points_for_next_level: int = 100
    points_left_to_next: int = 100
    multiplier: float = 1.0
    points_per_woodcutter: int = 4
    points_per_villager: int = 2
    sources: dict[str, dict[str, int]] = field(default_factory=dict)


@dataclass
class BlightState:
    is_blight_active: bool = False
    cysts_active: bool = False
    active_cysts: int = 0
    free_cysts: int = 0
    corruption_per_sec: float = 0.0
    predicted_pct: float = 0.0
    hearth_corruption: float = 0.0
    purging_fire_stock: int = 0


@dataclass
class BuildingInstance:
    id: int
    model: str
    category: str  # workshop | camp | gatherer | fishing | farm | mine | rain_catcher | hearth | house | institution | blight_post | storage | trading_post | relic
    workplaces: int = 0
    assigned_workers: int = 0
    active_recipes: list[str] = field(default_factory=list)
    rainpunk_unlocked: bool = False
    engines: list[int] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class OrderInfo:
    id: int
    model: str
    tier: str
    picked: bool
    is_failed: bool
    should_be_failable: bool
    time_left: float
    can_complete: bool
    seen: bool = True
    started: bool = False
    completed: bool = False
    display_name: str = ""
    can_be_failed: bool = False
    time_to_fail: float = 0.0
    objectives: list[dict[str, Any]] = field(default_factory=list)
    rewards: list[str] = field(default_factory=list)
    reward_details: list[dict[str, Any]] = field(default_factory=list)
    picks: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class BlueprintPickState:
    is_wild: bool = False
    options: list[dict[str, str]] = field(default_factory=list)
    rerolls_left: int = 0
    rerolls_used: int = 0
    extended_options: int = 0
    wild_picks_left: int = 0


@dataclass
class CornerstonePickState:
    options: list[str] = field(default_factory=list)
    rerolls_left: int = 0
    declines_used: int = 0
    active_cornerstones: list[str] = field(default_factory=list)
    option_details: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_details: list[dict[str, Any]] = field(default_factory=list)
    decline_payoff_amount: int = 0
    decline_payoff_good: str = ""
    can_extend: bool = False


@dataclass
class NewcomerGroup:
    index: int
    races: dict[str, int] = field(default_factory=dict)
    goods: dict[str, int] = field(default_factory=dict)


@dataclass
class TraderVisitState:
    present: bool = False
    trader: str = ""
    travel_progress: float = 0.0
    arrival_time: float = 0.0
    goods: dict[str, int] = field(default_factory=dict)
    offered_effects: list[dict[str, Any]] = field(default_factory=list)
    desired_goods: list[str] = field(default_factory=list)


@dataclass
class TradeRouteOffer:
    town_id: int
    town_name: str
    standing_level: int
    good_name: str
    good_amount: int
    price_amber: int
    fuel_provisions: int
    travel_time: float
    accepted: bool


@dataclass
class RelicInfo:
    id: int
    model: str
    seen: bool = True
    investigation_started: bool = False
    investigation_finished: bool = False
    work_progress: float = 0.0
    decision_index: int = -1
    display_name: str = ""
    danger_level: int = 0
    is_dangerous: bool = False
    is_negative: bool = False
    is_continuous: bool = False
    has_dynamic_effects: bool = False
    assigned_workers: int = 0
    max_workers: int = 2
    all_goods_delivered: bool = True
    full_work_time: float = 0.0
    expected_work_time_left: float = 0.0
    work_time_max_workers: float = 0.0
    next_effect_time_left: float = -1.0
    current_dynamic_effect: int = -1
    threat_effects: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SealInfo:
    is_sealed_biome: bool = False
    is_seal_completed: bool = False
    seal_found: bool = False
    active_stage_index: int = 0
    total_stages: int = 4
    completed_stages: int = 0
    current_plague: dict[str, Any] = field(default_factory=dict)
    next_plague: dict[str, Any] = field(default_factory=dict)
    stages: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class GladeInfo:
    model: str
    danger_level: int
    deposits: list[str] = field(default_factory=list)
    ore: list[str] = field(default_factory=list)
    lakes: list[str] = field(default_factory=list)
    springs: list[str] = field(default_factory=list)
    relics: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CapitalMetaState:
    level: int = 1
    exp: int = 0
    target_exp: int = 100
    is_ironman: bool = False
    currencies: dict[str, int] = field(default_factory=dict)
    unlocked_upgrades: list[str] = field(default_factory=list)
    owned_dlcs: list[int] = field(default_factory=lambda: [0])
    perks: dict[str, Any] = field(default_factory=dict)


@dataclass
class EmbarkationState:
    caravans: list[dict[str, Any]] = field(default_factory=list)
    goods_options: list[dict[str, Any]] = field(default_factory=list)
    buildings_options: list[dict[str, Any]] = field(default_factory=list)
    effects_options: list[dict[str, Any]] = field(default_factory=list)
    budget_points: int = 3
    difficulty: str = "0 Normal"
    biome: str = "Royal Woodlands"
    world_bonus_points: int = 0
    biome_is_reference: bool = False


@dataclass
class SettlementSnapshot:
    source: str = "save_file"  # live_bridge | save_file | simulation
    mode: str = "settlement"   # settlement | world_or_menu
    timestamp_ms: int = 0
    version: str = "1.11.5R"
    biome: str = "Royal Woodlands"
    map_name: str = ""
    difficulty: str = "0 Normal"
    prestige: int = 0
    year: int = 1
    season: int = 0            # 0=Drizzle, 1=Clearance, 2=Storm
    quarter: int = 0
    season_progress: float = 0.0
    time_till_next_season: float = 240.0
    drizzle_duration: float = 240.0
    clearance_duration: float = 240.0
    storm_duration: float = 120.0
    game_time: float = 0.0
    time_scale: float = 1.0
    finished: bool = False
    has_won: bool = False
    has_lost: bool = False
    reputation: float = 0.0
    reputation_to_win: int = 14
    impatience: float = 0.0
    impatience_limit: int = 14
    impatience_per_sec: float = 0.005
    reputation_sources: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    hostility: HostilityState = field(default_factory=HostilityState)
    blight: BlightState = field(default_factory=BlightState)
    species: dict[str, SpeciesState] = field(default_factory=dict)
    favorite_race: str | None = None
    consumption_permits: dict[str, dict[str, bool]] = field(default_factory=dict)
    raw_food_permits: dict[str, bool] = field(default_factory=dict)
    allowed_fuels: dict[str, bool] = field(default_factory=dict)
    goods: dict[str, int] = field(default_factory=dict)
    buildings: list[BuildingInstance] = field(default_factory=list)
    unlocked_buildings: list[str] = field(default_factory=list)
    building_recipes: dict[str, list[str]] = field(default_factory=dict)
    blueprint_pick: BlueprintPickState | None = None
    cornerstone_pick: CornerstonePickState = field(default_factory=CornerstonePickState)
    orders: list[OrderInfo] = field(default_factory=list)
    newcomers: list[NewcomerGroup] = field(default_factory=list)
    time_to_newcomers: float = 0.0
    trader: TraderVisitState = field(default_factory=TraderVisitState)
    trade_routes: list[TradeRouteOffer] = field(default_factory=list)
    seasonal_effects: list[dict[str, Any]] = field(default_factory=list)
    discovered_glades: list[GladeInfo] = field(default_factory=list)
    undiscovered_glades: dict[str, int] = field(default_factory=dict)
    active_relics: list[RelicInfo] = field(default_factory=list)
    hub_levels: list[int] = field(default_factory=list)
    hearth_burning_time_left: float = 0.0
    embarkation: EmbarkationState | None = None
    capital: CapitalMetaState | None = None
    seal: SealInfo | None = None
    biome_resources: dict[str, Any] = field(default_factory=dict)
    under_construction: list[str] = field(default_factory=list)
    fair_play_mode: bool = True

    @property
    def total_population(self) -> int:
        return sum(s.population for s in self.species.values())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AlertItem:
    severity: str  # CRITICAL | DECISION | OPTIMIZE | STRATEGY
    code: str
    title: str
    detail: str
    action: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DecisionRecommendation:
    category: str
    title: str
    best_option: str
    action_summary: str
    options: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AdvisorReport:
    source: str
    mode: str
    timestamp_ms: int
    summary: dict[str, Any]
    alerts: list[AlertItem] = field(default_factory=list)
    decisions: list[DecisionRecommendation] = field(default_factory=list)
    workforce_plan: dict[str, Any] = field(default_factory=dict)
    micro_plan: dict[str, Any] = field(default_factory=dict)
    win_roadmap: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "mode": self.mode,
            "timestamp_ms": self.timestamp_ms,
            "summary": self.summary,
            "alerts": [a.to_dict() for a in self.alerts],
            "decisions": [d.to_dict() for d in self.decisions],
            "workforce_plan": self.workforce_plan,
            "micro_plan": self.micro_plan,
            "win_roadmap": self.win_roadmap,
            "diagnostics": self.diagnostics,
        }
