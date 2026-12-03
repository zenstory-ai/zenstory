/**
 * Quota tracking, Beijing-midnight limit/network refusal resets, refund/stop notes,
 * and auto-upgrade prompt claiming for ChatPanel.
 *
 * @module components/chat/useChatQuotaAndStops
 */

import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { subscriptionApi, subscriptionQueryKeys } from "../../lib/subscriptionApi";
import {
  aiQuotaPeriodKey,
  isAiMessageLifetimeQuotaExhausted,
  isAiMessageQuotaExhausted,
  nextAiQuotaResetMs,
} from "../../hooks/useAiMessageQuota";
import { getUpgradePromptDefinition } from "../../config/upgradeExperience";
import { claimAutoUpgradePrompt } from "../../lib/upgradeTriggerStrategy";
import { reportActivationEvent } from "../../lib/activationEvents";
import { formatRoundDelivery, type RoundWrittenFile } from "../../lib/chatRoundEnd";
import type { QuotaRefundKind, RemovedPlaceholderFile } from "../../lib/agentApi";
import type { QuotaResponse } from "../../types/subscription";
import type { Message } from "../MessageList";
import { isNetworkQuotaRefusal } from "./chatHistoryHelpers";

export interface QuotaRefundState {
  projectId: string;
  kind: QuotaRefundKind;
  removedFiles: RemovedPlaceholderFile[];
}

export interface UserStopState {
  projectId: string;
  wroteFiles: boolean;
  counted: boolean;
  /** The files the server says this round wrote (done.written_files); empty from older servers. */
  writtenFiles: RoundWrittenFile[];
  unwrittenFiles?: RoundWrittenFile[];
}

export interface UseChatQuotaStateOptions {
  currentProjectId: string | null;
  userId: string | null;
  isMobile: boolean;
  queryClient: QueryClient;
}

export function useChatQuotaState({
  currentProjectId,
  userId,
  isMobile,
  queryClient,
}: UseChatQuotaStateOptions) {
  const { data: quota } = useQuery({
    queryKey: subscriptionQueryKeys.quota(),
    queryFn: () => subscriptionApi.getQuota(),
  });
  const aiMessageQuota = quota?.ai_conversations;
  // Same rule as the home page (a plan without a positive daily limit is never "used up").
  const lifetimeQuotaExhausted = isAiMessageLifetimeQuotaExhausted(aiMessageQuota);
  const quotaExhausted = isAiMessageQuotaExhausted(aiMessageQuota);
  // Pro (no daily limit) never hears about today's count, and neither does anyone while the
  // quota is still loading (it may turn out to be Pro).
  const showDailyCount = Boolean(aiMessageQuota) && aiMessageQuota?.limit !== -1;

  const invalidateQuota = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: subscriptionQueryKeys.quota() });
  }, [queryClient]);

  /** Today's used count in the cache when this round was sent (before the server reserved one). */
  const roundQuotaBaselineRef = useRef<number | null>(null);
  /** Lifetime used count in the cache when this round was sent (before the server reserved one). */
  const roundLifetimeBaselineRef = useRef<number | null>(null);

  /**
   * The server confirmed this round's AI message was refunded: put the cached count back to
   * where it was before the round right away (the refetch can take seconds, and the refund
   * note already says 「不计入」). min() makes a repeated frame a no-op.
   */
  const applyConfirmedRefund = useCallback(() => {
    const baseline = roundQuotaBaselineRef.current;
    const lifetimeBaseline = roundLifetimeBaselineRef.current;
    if (baseline == null && lifetimeBaseline == null) return;
    const restore = (old: QuotaResponse | undefined) =>
      old && old.ai_conversations.limit !== -1
        ? {
            ...old,
            ai_conversations: {
              ...old.ai_conversations,
              used:
                baseline != null
                  ? Math.min(old.ai_conversations.used, baseline)
                  : old.ai_conversations.used,
              ...(lifetimeBaseline != null && typeof old.ai_conversations.lifetime_used === "number"
                ? {
                    lifetime_used: Math.min(
                      old.ai_conversations.lifetime_used,
                      lifetimeBaseline,
                    ),
                  }
                : {}),
            },
          }
        : old;
    queryClient.setQueryData<QuotaResponse>(subscriptionQueryKeys.quota(), restore);
  }, [queryClient]);

  const reportQuotaBlockedSend = useCallback(
    (serverRefused: boolean) => {
      void reportActivationEvent(userId, {
        event_name: "ai_send_blocked_quota",
        surface: "chat",
        project_id: currentProjectId,
        server_refused: serverRefused,
        is_mobile: isMobile,
      });
    },
    [userId, currentProjectId, isMobile],
  );

  const [showQuotaUpgradeModal, setShowQuotaUpgradeModal] = useState(false);
  const [quotaRefund, setQuotaRefund] = useState<QuotaRefundState | null>(null);
  const [userStop, setUserStop] = useState<UserStopState | null>(null);

  return {
    aiMessageQuota,
    lifetimeQuotaExhausted,
    quotaExhausted,
    showDailyCount,
    invalidateQuota,
    roundQuotaBaselineRef,
    roundLifetimeBaselineRef,
    applyConfirmedRefund,
    reportQuotaBlockedSend,
    showQuotaUpgradeModal,
    setShowQuotaUpgradeModal,
    quotaRefund,
    setQuotaRefund,
    userStop,
    setUserStop,
  };
}

export interface UseChatQuotaEffectsAndNotesOptions {
  currentProjectId: string | null;
  aiMessageQuota: QuotaResponse["ai_conversations"] | undefined;
  quotaExhausted: boolean;
  showDailyCount: boolean;
  quotaRefund: QuotaRefundState | null;
  userStop: UserStopState | null;
  setShowQuotaUpgradeModal: Dispatch<SetStateAction<boolean>>;
  isStreaming: boolean;
  isThinking: boolean;
  isLoadingHistory: boolean;
  error: string | null;
  errorCode: string | null;
  clearError: () => void;
  messages: Message[];
  hasLastRetryForProject: boolean;
  t: TFunction;
  language: string | undefined;
}

export function useChatQuotaEffectsAndNotes({
  currentProjectId,
  aiMessageQuota,
  quotaExhausted,
  showDailyCount,
  quotaRefund,
  userStop,
  setShowQuotaUpgradeModal,
  isStreaming,
  isThinking,
  isLoadingHistory,
  error,
  errorCode,
  clearError,
  messages,
  hasLastRetryForProject,
  t,
  language,
}: UseChatQuotaEffectsAndNotesOptions) {
  const chatQuotaUpgradePrompt = getUpgradePromptDefinition("chat_quota_blocked");

  // 成本兜底与每日条数共用同一套标题和说明：不向作者透露第二个额度。
  const isAiLifetimeQuotaError = errorCode === "ERR_QUOTA_AI_LIFETIME_EXCEEDED";
  const isAiDailyQuotaLimit =
    errorCode === "ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED" ||
    errorCode === "ERR_QUOTA_AI_DAILY_COST_EXCEEDED";
  const isAiQuotaLimit = isAiDailyQuotaLimit || isAiLifetimeQuotaError;

  const [aiLimitHitUntil, setAiLimitHitUntil] = useState<number | null>(null);
  const [aiLifetimeLimitHit, setAiLifetimeLimitHit] = useState(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- lock blocked state until next Beijing midnight when server refuses on daily limit.
    if (isAiDailyQuotaLimit) setAiLimitHitUntil(nextAiQuotaResetMs(Date.now()));
  }, [isAiDailyQuotaLimit]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- lifetime free cap does not reset at midnight; keep locked until upgraded.
    if (isAiLifetimeQuotaError) setAiLifetimeLimitHit(true);
  }, [isAiLifetimeQuotaError]);

  const isNetworkQuotaLimit = isNetworkQuotaRefusal(errorCode);
  useEffect(() => {
    if (!isNetworkQuotaLimit) return;
    const timer = setTimeout(clearError, Math.max(0, nextAiQuotaResetMs(Date.now()) - Date.now()));
    return () => clearTimeout(timer);
  }, [isNetworkQuotaLimit, clearError]);

  // Upgraded elsewhere: paid plans are exempt, and the next send goes through.
  // Only clear when the quota *transitions* into unlimited (-1), not when a stale
  // cached Pro (-1) quota hasn't refetched yet after a Pro-to-Free expiry 402.
  const prevAiQuotaLimitRef = useRef<number | undefined>(aiMessageQuota?.limit);
  useEffect(() => {
    const currentLimit = aiMessageQuota?.limit;
    const prevLimit = prevAiQuotaLimitRef.current;
    prevAiQuotaLimitRef.current = currentLimit;
    if (currentLimit === -1 && prevLimit !== -1) {
      if (isNetworkQuotaLimit || isAiLifetimeQuotaError) clearError();
      // eslint-disable-next-line react-hooks/set-state-in-effect -- clear lifetime lock once upgraded to Pro.
      if (aiLifetimeLimitHit) setAiLifetimeLimitHit(false);
    }
  }, [isNetworkQuotaLimit, isAiLifetimeQuotaError, aiLifetimeLimitHit, aiMessageQuota?.limit, clearError]);

  const isAiDailyQuotaLimitRef = useRef(isAiDailyQuotaLimit);
  useEffect(() => {
    isAiDailyQuotaLimitRef.current = isAiDailyQuotaLimit;
  }, [isAiDailyQuotaLimit]);

  useEffect(() => {
    if (aiLimitHitUntil === null) return;
    const timer = setTimeout(() => {
      setAiLimitHitUntil(null);
      if (isAiDailyQuotaLimitRef.current) clearError();
    }, Math.max(0, aiLimitHitUntil - Date.now()));
    return () => clearTimeout(timer);
  }, [aiLimitHitUntil, clearError]);

  const aiLimitHit = aiLimitHitUntil !== null && aiMessageQuota?.limit !== -1;
  const isAiLifetimeQuotaLimit =
    aiMessageQuota?.limit !== -1 &&
    (aiLifetimeLimitHit || isAiLifetimeQuotaError || isAiMessageLifetimeQuotaExhausted(aiMessageQuota));
  /** AI messages are currently blocked (either lifetime or daily limit used up). */
  const aiSendBlocked = quotaExhausted || aiLimitHit || isAiLifetimeQuotaLimit;

  // Never pair a refund note with the used-up card: that would hint at a second, cost-based limit.
  const quotaRefundNote =
    quotaRefund && quotaRefund.projectId === currentProjectId && !isStreaming && !isAiQuotaLimit
      ? [
          showDailyCount
            ? t(
                quotaRefund.kind === "no_progress" || quotaRefund.kind === "no_change"
                  ? "chat:panel.notCharged"
                  : quotaRefund.kind === "stopped"
                    ? "chat:panel.notChargedStopped"
                    : "chat:panel.notChargedError",
              )
            : quotaRefund.kind === "stopped"
              ? t("chat:panel.stoppedNothingWritten", {
                  defaultValue: "已停止，这一轮还没有开始生成。",
                })
              : null,
        ]
          .filter(Boolean)
          .join("")
          .trim() || null
      : null;

  const resendAfterStop = Boolean(
    quotaRefundNote &&
      quotaRefund?.kind === "stopped" &&
      hasLastRetryForProject,
  );

  const stopRefunded =
    quotaRefund?.projectId === currentProjectId && quotaRefund?.kind === "stopped";
  const userStopNote =
    userStop && userStop.projectId === currentProjectId && !isStreaming && !stopRefunded
      ? [
          t("chat:panel.userStopped", { defaultValue: "已停止" }),
          userStop.writtenFiles.length > 0 || (userStop.unwrittenFiles?.length ?? 0) > 0
            ? formatRoundDelivery(
                t,
                userStop.writtenFiles,
                userStop.unwrittenFiles ?? [],
                language,
              )
            : userStop.wroteFiles
              ? t("chat:panel.userStoppedSaved", { defaultValue: "已写入的内容已保存" })
              : null,
          userStop.counted && showDailyCount
            ? t("chat:panel.userStoppedCounted", { defaultValue: "本条计入今日 AI 消息" })
            : null,
        ]
          .filter(Boolean)
          .join(" · ")
      : null;

  const lastMessage = messages[messages.length - 1];
  // 模型没看到的补充有自己的说明和「放回输入框」，不再提供「重新发送」（那会直接计额发出）。
  const unansweredUserMessage =
    lastMessage?.role === "user" &&
    !lastMessage.steeringUnseen &&
    !isStreaming &&
    !isThinking &&
    !isLoadingHistory &&
    !error
      ? lastMessage
      : null;

  const quotaAccount = subscriptionQueryKeys.status()[1];
  const quotaPeriod = aiQuotaPeriodKey(aiMessageQuota?.reset_at);
  useEffect(() => {
    if (
      isAiQuotaLimit &&
      chatQuotaUpgradePrompt.surface === "modal" &&
      claimAutoUpgradePrompt(quotaAccount, chatQuotaUpgradePrompt.source, quotaPeriod)
    ) {
      setShowQuotaUpgradeModal(true);
    }
  }, [
    chatQuotaUpgradePrompt.surface,
    chatQuotaUpgradePrompt.source,
    isAiQuotaLimit,
    quotaAccount,
    quotaPeriod,
    setShowQuotaUpgradeModal,
  ]);

  return {
    isAiQuotaLimit,
    isAiLifetimeQuotaLimit,
    isNetworkQuotaLimit,
    aiSendBlocked,
    quotaRefundNote,
    resendAfterStop,
    userStopNote,
    unansweredUserMessage,
  };
}
