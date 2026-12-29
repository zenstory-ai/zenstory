"""
Database models module.

Exports all database entities and models.
"""

from .activation_event import (
    ACTIVATION_EVENT_AI_FILE_OPENED,
    ACTIVATION_EVENT_AI_SEND_BLOCKED_QUOTA,
    ACTIVATION_EVENT_DASHBOARD_VIEWED,
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
    ACTIVATION_EVENT_FIRST_AI_MESSAGE_SENT,
    ACTIVATION_EVENT_FIRST_AI_REPLY_SUCCEEDED,
    ACTIVATION_EVENT_FIRST_FILE_SAVED,
    ACTIVATION_EVENT_NAMES,
    ACTIVATION_EVENT_PERSONA_SUBMITTED,
    ACTIVATION_EVENT_PROJECT_CREATED,
    ACTIVATION_EVENT_SIGNUP_SUCCESS,
    CLIENT_REPORTED_ACTIVATION_EVENTS,
    ActivationEvent,
)
from .agent_api_key import (
    DEFAULT_SCOPES,
    AgentApiKey,
)
from .agent_round_metric import AgentRoundMetric
from .ai_cost_budget import AICostDailyBudget, AICostReservation
from .announcement import AnnouncementConfig
from .chat_message_archive import ChatMessageArchive
from .chat_message_ux_summary import ChatMessageUxSummary
from .entities import (
    AgentArtifactLedger,
    ChatMessage,
    ChatSession,
    Project,
    Snapshot,
    SystemPromptConfig,
    User,
)
from .feedback import UserFeedback
from .file_model import (
    FILE_TYPE_CHARACTER,
    FILE_TYPE_DRAFT,
    FILE_TYPE_FOLDER,
    FILE_TYPE_LORE,
    FILE_TYPE_OUTLINE,
    FILE_TYPE_SCRIPT,
    FILE_TYPE_SNIPPET,
    File,
)
from .file_version import (
    CHANGE_SOURCE_AI,
    CHANGE_SOURCE_SYSTEM,
    CHANGE_SOURCE_USER,
    CHANGE_TYPE_AI_EDIT,
    CHANGE_TYPE_AUTO_SAVE,
    CHANGE_TYPE_CREATE,
    CHANGE_TYPE_EDIT,
    CHANGE_TYPE_RESTORE,
    VERSION_BASE_INTERVAL,
    FileVersion,
)
from .free_ai_network_quota import FreeAINetworkReservation
from .inspiration import Inspiration
from .llm_usage import LLMUsageEvent
from .material_models import (
    Chapter,
    Character,
    CharacterRelationship,
    GoldenFinger,
    IngestionJob,
    Novel,
    Plot,
    ProcessCheckpoint,
    Story,
    StoryLine,
    StoryPlotLink,
    WorldView,
)
from .material_trial import MaterialTrialNetworkSeat
from .payment import PaymentOrder
from .persona_profile import UserPersonaProfile
from .points import (
    CheckInRecord,
    PointsTransaction,
)
from .public_skill import PublicSkill
from .referral import (
    REFERRAL_STATUS_COMPLETED,
    REFERRAL_STATUS_PENDING,
    REFERRAL_STATUS_REWARDED,
    REWARD_TYPE_POINTS,
    InviteCode,
    Referral,
    UserReward,
    UserStats,
)
from .refresh_token import RefreshTokenRecord
from .skill import UserSkill
from .skill_resource import SkillResource
from .subscription import (
    AdminAuditLog,
    RedemptionCode,
    SubscriptionHistory,
    SubscriptionPlan,
    UsageQuota,
    UserSubscription,
)
from .upgrade_funnel_event import (
    UPGRADE_FUNNEL_ACTION_CLICK,
    UPGRADE_FUNNEL_ACTION_CONVERSION,
    UPGRADE_FUNNEL_ACTION_EXPOSE,
    UPGRADE_FUNNEL_ACTIONS,
    UPGRADE_FUNNEL_CTAS,
    UPGRADE_FUNNEL_EVENT_NAME_BY_ACTION,
    UPGRADE_FUNNEL_SURFACES,
    UpgradeFunnelEvent,
)
from .user_added_skill import UserAddedSkill
from .user_friction import UserFrictionDaily
from .user_preference import UserPreference
from .workspace_onboarding import WorkspaceOnboarding

__all__ = [
    "AICostDailyBudget",
    "AICostReservation",
    "FreeAINetworkReservation",
    "MaterialTrialNetworkSeat",
    "AnnouncementConfig",
    # Entities
    "User",
    "WorkspaceOnboarding",
    "Project",
    "AgentArtifactLedger",
    "Snapshot",
    "ChatSession",
    "ChatMessage",
    "ChatMessageArchive",
    "ChatMessageUxSummary",
    "SystemPromptConfig",
    # File models
    "File",
    "FileVersion",
    "UserFeedback",
    # File type constants
    "FILE_TYPE_OUTLINE",
    "FILE_TYPE_DRAFT",
    "FILE_TYPE_CHARACTER",
    "FILE_TYPE_LORE",
    "FILE_TYPE_SNIPPET",
    "FILE_TYPE_SCRIPT",
    "FILE_TYPE_FOLDER",
    # FileVersion constants
    "VERSION_BASE_INTERVAL",
    "CHANGE_TYPE_CREATE",
    "CHANGE_TYPE_EDIT",
    "CHANGE_TYPE_AI_EDIT",
    "CHANGE_TYPE_RESTORE",
    "CHANGE_TYPE_AUTO_SAVE",
    "CHANGE_SOURCE_USER",
    "CHANGE_SOURCE_AI",
    "CHANGE_SOURCE_SYSTEM",
    # Skill model
    "UserSkill",
    "SkillResource",
    "PublicSkill",
    "UserAddedSkill",
    # Material library models
    "Novel",
    "Chapter",
    "Plot",
    "Story",
    "StoryLine",
    "StoryPlotLink",
    "Character",
    "CharacterRelationship",
    "GoldenFinger",
    "WorldView",
    "IngestionJob",
    "ProcessCheckpoint",
    # Inspiration model
    "Inspiration",
    # Referral system models
    "InviteCode",
    "Referral",
    "UserReward",
    "UserStats",
    # Referral system constants
    "REFERRAL_STATUS_PENDING",
    "REFERRAL_STATUS_COMPLETED",
    "REFERRAL_STATUS_REWARDED",
    "REWARD_TYPE_POINTS",
    # Subscription models
    "SubscriptionPlan",
    "UserSubscription",
    "RedemptionCode",
    "UsageQuota",
    "SubscriptionHistory",
    "AdminAuditLog",
    "PaymentOrder",
    # LLM usage & round latency ledgers
    "LLMUsageEvent",
    "AgentRoundMetric",
    # Points and check-in models
    "PointsTransaction",
    "CheckInRecord",
    "UserPersonaProfile",
    "UserPreference",
    # Auth security models
    "RefreshTokenRecord",
    # Agent API Key models
    "AgentApiKey",
    "DEFAULT_SCOPES",
    # Daily refusals and failures per account
    "UserFrictionDaily",
    # Activation events
    "ActivationEvent",
    "ACTIVATION_EVENT_SIGNUP_SUCCESS",
    "ACTIVATION_EVENT_PROJECT_CREATED",
    "ACTIVATION_EVENT_FIRST_FILE_SAVED",
    "ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED",
    "ACTIVATION_EVENT_FIRST_AI_MESSAGE_SENT",
    "ACTIVATION_EVENT_FIRST_AI_REPLY_SUCCEEDED",
    "ACTIVATION_EVENT_PERSONA_SUBMITTED",
    "ACTIVATION_EVENT_DASHBOARD_VIEWED",
    "ACTIVATION_EVENT_AI_FILE_OPENED",
    "ACTIVATION_EVENT_AI_SEND_BLOCKED_QUOTA",
    "CLIENT_REPORTED_ACTIVATION_EVENTS",
    "ACTIVATION_EVENT_NAMES",
    # Upgrade funnel events
    "UpgradeFunnelEvent",
    "UPGRADE_FUNNEL_ACTION_EXPOSE",
    "UPGRADE_FUNNEL_ACTION_CLICK",
    "UPGRADE_FUNNEL_ACTION_CONVERSION",
    "UPGRADE_FUNNEL_ACTIONS",
    "UPGRADE_FUNNEL_EVENT_NAME_BY_ACTION",
    "UPGRADE_FUNNEL_SURFACES",
    "UPGRADE_FUNNEL_CTAS",
]
