// Subscription tier type
export type SubscriptionTier = "free" | "pro";
export type SubscriptionStatus = "active" | "expired" | "cancelled" | "none";

// Subscription plan features
export interface SubscriptionFeatures {
  ai_conversations_per_day?: number; // -1 = unlimited
  ai_conversations_lifetime?: number; // -1 = unlimited
  /** @deprecated Unenforced legacy configuration, absent from public plan rights. */
  context_window_tokens?: number;
  file_versions_per_file?: number;
  max_projects?: number; // -1 = unlimited
  export_formats?: string[];
  /** @deprecated Unenforced legacy configuration. */
  custom_prompts?: boolean;
  materials_library_access?: boolean;
  /** @deprecated Uploads consume material_decompositions, not a second quota. */
  material_uploads?: number;
  material_decompositions?: number;
  custom_skills?: number; // -1 = unlimited
  inspiration_copies_monthly?: number; // -1 = unlimited
  /** @deprecated Unenforced legacy configuration. */
  priority_support?: boolean;
  [key: string]: unknown;
}

// Subscription plan
export interface SubscriptionPlan {
  id: string;
  name: SubscriptionTier;
  display_name: string;
  display_name_en?: string;
  price_monthly_cents: number;
  price_yearly_cents: number;
  price_monthly_usd_cents?: number;
  price_yearly_usd_cents?: number;
  features: SubscriptionFeatures;
  /** Admin plans only: the resolved entitlements users get (defaults filled, export formats normalized). */
  effective_features?: SubscriptionFeatures;
  is_active: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface SubscriptionCatalogEntitlements {
  /** Missing from APIs that predate the daily AI conversation entitlement. */
  ai_conversations_per_day?: number;
  /** Lifetime free-trial cap (-1 or absent = unlimited). */
  ai_conversations_lifetime?: number;
  /** @deprecated Fixed at zero for compatibility; not a runtime entitlement. */
  writing_credits_monthly: number;
  /** @deprecated Fixed at zero for compatibility; not a runtime entitlement. */
  agent_runs_monthly: number;
  active_projects_limit: number;
  /** Missing from older APIs during a rolling release. */
  file_versions_per_file?: number;
  materials_library_access: boolean;
  /** @deprecated Fixed neutral zero for cached clients. */
  material_uploads_monthly: number;
  material_decompositions_monthly: number;
  custom_skills_limit: number;
  inspiration_copies_monthly: number;
  export_formats: string[];
}

export interface SubscriptionCatalogTier {
  id: string;
  name: string;
  display_name: string;
  display_name_en?: string;
  price_monthly_cents: number;
  price_yearly_cents: number;
  price_monthly_usd_cents?: number;
  price_yearly_usd_cents?: number;
  recommended: boolean;
  summary_key: string;
  target_user_key: string;
  entitlements: SubscriptionCatalogEntitlements;
}

export interface SubscriptionCatalogResponse {
  version: string;
  comparison_mode: string;
  pricing_anchor_monthly_cents: number;
  tiers: SubscriptionCatalogTier[];
}

// User subscription
export interface UserSubscription {
  id: string;
  user_id: string;
  plan_id: string;
  plan?: SubscriptionPlan;
  status: SubscriptionStatus;
  current_period_start: string;
  current_period_end: string;
  cancel_at_period_end: boolean;
  created_at: string;
  updated_at: string;
}

// Usage quota
export interface UsageQuota {
  id: string;
  user_id: string;
  period_start: string;
  period_end: string;
  ai_conversations_used: number;
  last_reset_at: string;
  created_at: string;
  updated_at: string;
}

// API Response types
export interface SubscriptionStatusResponse {
  tier: SubscriptionTier;
  status: SubscriptionStatus;
  display_name: string;
  display_name_en?: string | null;
  current_period_end: string | null;
  days_remaining: number | null;
  features: SubscriptionFeatures;
  /** Set when a paid plan expired within the recent post-expiry window (30 days). */
  last_expired_plan?: SubscriptionTier | string | null;
  expired_at?: string | null;
}

export interface QuotaResponse {
  ai_conversations: QuotaMetric;
  projects: QuotaMetric;
  material_uploads: QuotaMetric;
  material_decompositions: QuotaMetric;
  skill_creates: QuotaMetric;
  inspiration_copies: QuotaMetric;
  /** Free material-breakdown trial; absent from older servers. */
  material_trial?: MaterialTrial;
}

/** One free breakdown per account, ever: the first `max_chapters` chapters, `max_characters` in total. */
export interface MaterialTrial {
  available: boolean;
  used: boolean;
  max_chapters: number;
  max_characters: number;
}

export interface QuotaMetric {
  used: number;
  limit: number;
  reset_at: string | null;
  lifetime_used?: number | null;
  lifetime_limit?: number | null;
}

export interface RedeemCodeRequest {
  code: string;
  source?: string;
}

export interface RedeemCodeResponse {
  success: boolean;
  message: string;
  tier?: SubscriptionTier;
  duration_days?: number;
  subscription?: UserSubscription;
}
