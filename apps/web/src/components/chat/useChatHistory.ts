/**
 * Chat history loading (/bootstrap handoff + fallback), load-earlier pagination
 * with scroll-anchor preservation, assistant backend message hydration, feedback
 * submission, and no-replay new-session creation for ChatPanel.
 *
 * @module components/chat/useChatHistory
 */

import {
  useCallback,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import type { QueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import type { Message } from "../MessageList";
import {
  createNewSession,
  getRecentMessages,
  submitMessageFeedback,
  type ChatMessage,
  type MessageFeedbackVote,
} from "../../lib/chatApi";
import {
  BOOTSTRAP_DEFAULT_CHAT_LIMIT,
  markBootstrappedChatConsumed,
  peekBootstrappedChat,
} from "../../lib/workbenchBootstrap";
import { parseUTCDate } from "../../lib/dateUtils";
import { logger } from "../../lib/logger";
import { toast } from "../../lib/toast";
import {
  findUnassignedAssistantMessage,
  mapBackendHistoryMessages,
  mergeEarlierHistoryMessages,
  mergeReconciledMessages,
  normalizeFeedbackFromResponse,
  parseMessageFeedbackFromMetadata,
  parseMessageMetadataObject,
} from "./chatHistoryHelpers";
import type { SuggestionDisplayState } from "./useChatSuggestionsController";

export interface UseChatHistoryOptions {
  currentProjectIdRef: MutableRefObject<string | null>;
  userId: string | null;
  queryClient: QueryClient;
  t: TFunction;
  setMessages: Dispatch<SetStateAction<Message[]>>;
  messagesRef?: MutableRefObject<Message[]>;
  currentAgentSessionIdRef: MutableRefObject<string | null>;
  setSuggestionDisplayState: Dispatch<SetStateAction<SuggestionDisplayState>>;
  onResetScrollForError: () => void;
  /** 整段历史被替换（载入、切换或新建对话）时调用；本页只属于上一段历史的临时提示随之清掉。 */
  onHistoryReplaced?: () => void;
}

const EARLIER_HISTORY_CURSOR_PAGE_SIZE = 50;

export function useChatHistory({
  currentProjectIdRef,
  userId,
  queryClient,
  t,
  setMessages,
  messagesRef,
  currentAgentSessionIdRef,
  setSuggestionDisplayState,
  onResetScrollForError,
  onHistoryReplaced,
}: UseChatHistoryOptions) {
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [hasMoreHistory, setHasMoreHistory] = useState(false);
  const [isLoadingMoreHistory, setIsLoadingMoreHistory] = useState(false);
  const [feedbackPendingMessageId, setFeedbackPendingMessageId] = useState<string | null>(null);
  const [isCreatingSession, setIsCreatingSession] = useState(false);
  const [sessionRecoveryError, setSessionRecoveryError] = useState<string | null>(null);
  const [currentSessionTitle, setCurrentSessionTitle] = useState<string | null>(null);

  const historyLimitRef = useRef(50);
  const oldestLoadedBackendIdRef = useRef<string | null>(null);
  const historyRequestSeqRef = useRef(0);
  const newSessionRequestSeqRef = useRef(0);
  const creatingSessionRef = useRef<number | null>(null);
  const sessionRecoveryBlockedRef = useRef<string | null>(null);
  const lastLoadedProjectRef = useRef<string | null>(null);

  const hydrateAssistantBackendMessage = useCallback(
    async (
      projectId: string,
      localMessageId: string,
      expectedContent: string,
      options?: {
        assistantMessageId?: string;
        expectedSessionId?: string | null;
      },
    ) => {
      if (currentProjectIdRef.current !== projectId) return;

      try {
        const recentMessages = options?.assistantMessageId
          ? await getRecentMessages(projectId, 50, undefined, options.assistantMessageId)
          : await getRecentMessages(projectId, 50);
        if (currentProjectIdRef.current !== projectId) return;

        setMessages((prev) => {
          const localMessage = prev.find((item) => item.id === localMessageId);
          if (
            !localMessage ||
            (localMessage.backendMessageId &&
              localMessage.backendMessageId !== options?.assistantMessageId)
          ) {
            return prev;
          }

          const assignedBackendIds = new Set(
            prev
              .filter((item) => item.id !== localMessageId)
              .map((item) => item.backendMessageId)
              .filter((id): id is string => Boolean(id)),
          );

          const matchedMessage = options?.assistantMessageId
            ? recentMessages.find(
                (message) =>
                  message.id === options.assistantMessageId &&
                  message.role === "assistant" &&
                  !assignedBackendIds.has(message.id),
              ) ?? null
            : findUnassignedAssistantMessage(
                recentMessages,
                assignedBackendIds,
                expectedContent,
                options?.expectedSessionId,
              );
          if (!matchedMessage) return prev;

          const matchedFeedback = parseMessageFeedbackFromMetadata(
            parseMessageMetadataObject(matchedMessage.metadata),
          );

          return prev.map((item) =>
            item.id === localMessageId
              ? {
                  ...item,
                  backendMessageId: matchedMessage.id,
                  feedback: matchedFeedback ?? item.feedback,
                  timestamp: parseUTCDate(matchedMessage.created_at),
                }
              : item,
          );
        });
      } catch (error) {
        logger.error("Failed to hydrate assistant backend message:", error);
      }
    },
    [currentProjectIdRef, setMessages],
  );

  const loadChatHistory = useCallback(
    async (projectId: string, recoverSession = false): Promise<Message[] | null> => {
      sessionRecoveryBlockedRef.current = projectId;
      setSessionRecoveryError(null);
      const requestId = ++historyRequestSeqRef.current;
      setIsLoadingHistory(true);
      try {
        let historyMessages: ChatMessage[] | null = null;
        let hasMore = false;
        let hydratedSessionId: string | null = null;
        let hydratedSessionTitle: string | null = null;
        let loadedLimit = 50;

        if (!recoverSession) {
          const pendingBootstrap = peekBootstrappedChat(queryClient, userId, projectId);
          if (pendingBootstrap) {
            const bootstrapped = await pendingBootstrap.promise;
            if (currentProjectIdRef.current !== projectId || requestId !== historyRequestSeqRef.current) {
              return null;
            }
            markBootstrappedChatConsumed(queryClient, userId, projectId, pendingBootstrap);
            if (bootstrapped?.chatReady) {
              historyMessages = bootstrapped.data.recent_messages || [];
              hasMore = Boolean(bootstrapped.data.has_more_messages);
              hydratedSessionId = bootstrapped.data.chat_session?.id ?? null;
              hydratedSessionTitle = bootstrapped.data.chat_session?.title ?? null;
              loadedLimit = Math.max(BOOTSTRAP_DEFAULT_CHAT_LIMIT, historyMessages.length);
            }
          }
        }

        if (historyMessages === null) {
          historyMessages = await getRecentMessages(projectId, 50);
          hasMore = historyMessages.length >= 50;
          loadedLimit = 50;
        }

        if (currentProjectIdRef.current !== projectId || requestId !== historyRequestSeqRef.current) {
          return null;
        }

        const loadedMessages = mapBackendHistoryMessages(historyMessages, t);

        setMessages(loadedMessages);
        oldestLoadedBackendIdRef.current =
          loadedMessages.find((msg) => Boolean(msg.backendMessageId))?.backendMessageId ?? null;
        onHistoryReplaced?.();
        historyLimitRef.current = loadedLimit;
        setHasMoreHistory(hasMore);
        sessionRecoveryBlockedRef.current = null;
        setSessionRecoveryError(null);
        if (recoverSession) {
          currentAgentSessionIdRef.current = historyMessages.at(-1)?.session_id ?? null;
          setCurrentSessionTitle(null);
        } else {
          currentAgentSessionIdRef.current =
            hydratedSessionId ?? historyMessages.at(-1)?.session_id ?? null;
          setCurrentSessionTitle(hydratedSessionTitle);
        }
        return loadedMessages;
      } catch (err) {
        logger.error("Failed to load chat history:", err);
        if (currentProjectIdRef.current !== projectId || requestId !== historyRequestSeqRef.current) {
          return null;
        }
        setMessages([]);
        oldestLoadedBackendIdRef.current = null;
        onHistoryReplaced?.();
        setHasMoreHistory(false);
        onResetScrollForError();
        setFeedbackPendingMessageId(null);
        setSessionRecoveryError(projectId);
        setSuggestionDisplayState("ready");
        return null;
      } finally {
        if (requestId === historyRequestSeqRef.current && currentProjectIdRef.current === projectId) {
          setIsLoadingHistory(false);
        }
      }
    },
    [
      currentAgentSessionIdRef,
      currentProjectIdRef,
      onHistoryReplaced,
      onResetScrollForError,
      queryClient,
      setMessages,
      setSuggestionDisplayState,
      t,
      userId,
    ],
  );

  const loadEarlierMessages = useCallback(
    async (params: {
      isHistoryLoadBlockedRef: MutableRefObject<boolean>;
      sendLockRef: MutableRefObject<boolean>;
      newChatAfterStopRef: MutableRefObject<boolean>;
      messagesScrollContainerRef: MutableRefObject<HTMLDivElement | null>;
      shouldAutoScrollRef: MutableRefObject<boolean>;
      oldestBackendMessageId?: string | null;
    }) => {
      const projectId = currentProjectIdRef.current;
      if (
        !projectId ||
        isLoadingMoreHistory ||
        isLoadingHistory ||
        params.isHistoryLoadBlockedRef.current ||
        params.sendLockRef.current ||
        creatingSessionRef.current !== null ||
        params.newChatAfterStopRef.current
      ) {
        return;
      }
      const oldestBackendId =
        params.oldestBackendMessageId ??
        messagesRef?.current.find((msg) => Boolean(msg.backendMessageId))?.backendMessageId ??
        oldestLoadedBackendIdRef.current;
      const useCursor = Boolean(oldestBackendId);
      const targetLimit = useCursor
        ? EARLIER_HISTORY_CURSOR_PAGE_SIZE
        : historyLimitRef.current < 50
          ? 50
          : 100;
      const fetchLimit = useCursor
        ? EARLIER_HISTORY_CURSOR_PAGE_SIZE + 1
        : targetLimit < 100
          ? targetLimit + 1
          : 100;
      const requestId = ++historyRequestSeqRef.current;
      const container = params.messagesScrollContainerRef.current;
      const prevScrollHeight = container?.scrollHeight ?? 0;
      const prevScrollTop = container?.scrollTop ?? 0;

      setIsLoadingMoreHistory(true);
      try {
        const olderMessages = useCursor
          ? await getRecentMessages(projectId, fetchLimit, { beforeId: oldestBackendId! })
          : await getRecentMessages(projectId, fetchLimit);
        if (
          currentProjectIdRef.current !== projectId ||
          requestId !== historyRequestSeqRef.current ||
          params.isHistoryLoadBlockedRef.current ||
          params.sendLockRef.current ||
          creatingSessionRef.current !== null ||
          params.newChatAfterStopRef.current
        ) {
          return;
        }
        const activeSessionId = currentAgentSessionIdRef.current;
        if (
          activeSessionId &&
          olderMessages.some((msg) => Boolean(msg.session_id) && msg.session_id !== activeSessionId)
        ) {
          setHasMoreHistory(false);
          return;
        }
        const hasMore = useCursor
          ? olderMessages.length > EARLIER_HISTORY_CURSOR_PAGE_SIZE
          : targetLimit < 100 && olderMessages.length > targetLimit;
        const displayedMessages = hasMore
          ? olderMessages.slice(olderMessages.length - targetLimit)
          : olderMessages;
        params.shouldAutoScrollRef.current = false;
        const mappedEarlier = mapBackendHistoryMessages(displayedMessages, t);
        let didPrepend = false;
        setMessages((prev) => {
          const merged = mergeEarlierHistoryMessages(mappedEarlier, prev, { cursorPrepend: useCursor });
          didPrepend = merged !== prev;
          return merged;
        });
        if (didPrepend) {
          const nextOldestBackendId =
            mappedEarlier.find((msg) => Boolean(msg.backendMessageId))?.backendMessageId ?? null;
          if (nextOldestBackendId) {
            oldestLoadedBackendIdRef.current = nextOldestBackendId;
          }
          if (!useCursor) {
            historyLimitRef.current = targetLimit;
          }
          setHasMoreHistory(hasMore);
        } else if (useCursor) {
          setHasMoreHistory(false);
        }
        if (container) {
          requestAnimationFrame(() => {
            const delta = container.scrollHeight - prevScrollHeight;
            if (delta > 0) {
              container.scrollTop = prevScrollTop + delta;
            }
          });
        }
      } catch (err) {
        logger.error("Failed to load earlier chat history:", err);
      } finally {
        if (currentProjectIdRef.current === projectId && requestId === historyRequestSeqRef.current) {
          setIsLoadingMoreHistory(false);
        }
      }
    },
    [
      currentAgentSessionIdRef,
      currentProjectIdRef,
      isLoadingHistory,
      isLoadingMoreHistory,
      messagesRef,
      setMessages,
      t,
    ],
  );

  const handleSubmitFeedback = useCallback(
    async (message: Message, vote: MessageFeedbackVote) => {
      const backendMessageId = message.backendMessageId ?? null;
      if (!backendMessageId) {
        toast.error(t("chat:feedback.unsupported"));
        return;
      }

      setFeedbackPendingMessageId(message.id);
      try {
        const response = await submitMessageFeedback(backendMessageId, { vote });
        const normalizedFeedback = normalizeFeedbackFromResponse(
          response.feedback,
          vote,
          response.updated_at,
        );

        setMessages((prev) =>
          prev.map((item) =>
            item.id === message.id
              ? {
                  ...item,
                  backendMessageId,
                  feedback: normalizedFeedback,
                }
              : item,
          ),
        );
      } catch (error) {
        logger.error("Failed to submit message feedback:", error);
        toast.error(t("chat:feedback.submitFailed"));
      } finally {
        setFeedbackPendingMessageId(null);
      }
    },
    [setMessages, t],
  );

  const runNewSession = useCallback(
    async (params: {
      projectId: string | null;
      setStarterProjectId: Dispatch<SetStateAction<string | null>>;
      resetSuggestionsForNewRound: () => void;
      resetPendingContextClears: () => void;
      resetScrollState: () => void;
      clearStreamItems: () => void;
      clearMatchedSkills: () => void;
      resetStream: () => void;
      clearQuotaAndStop: () => void;
      requestInitialSuggestions: (projectId: string, sourceMessages: Message[]) => Promise<void>;
    }) => {
      const { projectId } = params;
      if (!projectId || creatingSessionRef.current !== null) return;
      const requestSeq = ++newSessionRequestSeqRef.current;
      creatingSessionRef.current = requestSeq;
      setIsCreatingSession(true);
      params.setStarterProjectId(null);
      params.resetSuggestionsForNewRound();
      const ownsRequest = () =>
        currentProjectIdRef.current === projectId && requestSeq === newSessionRequestSeqRef.current;

      try {
        const created = await createNewSession(projectId);
        if (!ownsRequest()) return;
        params.resetPendingContextClears();
        currentAgentSessionIdRef.current = created.id;
        setCurrentSessionTitle(created.title ?? null);
        sessionRecoveryBlockedRef.current = null;
        setSessionRecoveryError(null);
        historyRequestSeqRef.current += 1;
        setIsLoadingHistory(false);
        setHasMoreHistory(false);
        setIsLoadingMoreHistory(false);
        setMessages([]);
        oldestLoadedBackendIdRef.current = null;
        onHistoryReplaced?.();
        params.resetScrollState();
        setFeedbackPendingMessageId(null);
        params.clearStreamItems();
        params.clearMatchedSkills();
        params.resetStream();
        params.clearQuotaAndStop();
        // Suggestions cannot turn a committed session into a creation failure.
        void params.requestInitialSuggestions(projectId, []).catch((error) => {
          logger.error("Failed to load new-session suggestions:", error);
          if (ownsRequest()) setSuggestionDisplayState("fallback");
        });
      } catch (err) {
        logger.error("Failed to create new session:", err);
        if (!ownsRequest()) return;
        currentAgentSessionIdRef.current = null;
        params.resetStream();
        params.clearStreamItems();
        params.clearMatchedSkills();
        setSuggestionDisplayState("fallback");
        // A failed response may follow a committed creation. Read the actual
        // active history; never replay the POST or guess that the old chat won.
        const recoveredMessages = await loadChatHistory(projectId, true);
        if (recoveredMessages !== null && ownsRequest()) {
          toast.error(t("chat:panel.newSessionFailed"));
        }
      } finally {
        if (ownsRequest() && creatingSessionRef.current === requestSeq) {
          creatingSessionRef.current = null;
          setIsCreatingSession(false);
        }
      }
    },
    [
      currentAgentSessionIdRef,
      currentProjectIdRef,
      loadChatHistory,
      onHistoryReplaced,
      setMessages,
      setSuggestionDisplayState,
      t,
    ],
  );

  const reconcileAfterDisconnect = useCallback(
    async (
      projectId: string,
      baselineBackendIds: ReadonlySet<string>,
      expectedSessionId: string | null,
      shouldApply: () => boolean = () => true,
      afterBackendId?: string | null,
    ): Promise<boolean> => {
      const expectedHistorySeq = historyRequestSeqRef.current;
      const expectedNewSessionSeq = newSessionRequestSeqRef.current;
      const canApply = () =>
        currentProjectIdRef.current === projectId &&
        historyRequestSeqRef.current === expectedHistorySeq &&
        newSessionRequestSeqRef.current === expectedNewSessionSeq &&
        creatingSessionRef.current === null &&
        shouldApply();

      if (!canApply()) return false;
      try {
        // Strictly read-only GET reconcile — never retry a generation POST.
        // Prefer `after_id` cursor when a prior backend message ID exists so reconnect
        // checks only transfer newly persisted rows instead of re-fetching 50 historical rows.
        const recentMessages = afterBackendId
          ? await getRecentMessages(projectId, 50, { afterId: afterBackendId })
          : await getRecentMessages(projectId, 50);
        if (!canApply()) return false;

        const hasNewPersistedAssistant = recentMessages.some((msg) => {
          if (msg.role !== "assistant") return false;
          if (baselineBackendIds.has(msg.id)) return false;
          if (expectedSessionId && msg.session_id && msg.session_id !== expectedSessionId) {
            return false;
          }
          if (msg.content && msg.content.trim().length > 0) return true;
          if (msg.tool_calls && msg.tool_calls.trim().length > 2) return true;
          if (msg.metadata && msg.metadata.trim().length > 2) return true;
          return false;
        });

        if (!hasNewPersistedAssistant) return false;

        const mappedRecent = mapBackendHistoryMessages(recentMessages, t);
        if (!canApply()) return false;

        setMessages((prev) => {
          if (!canApply()) return prev;
          return mergeReconciledMessages(prev, mappedRecent, afterBackendId);
        });
        if (!canApply()) return false;
        currentAgentSessionIdRef.current =
          recentMessages.at(-1)?.session_id ?? currentAgentSessionIdRef.current;
        return true;
      } catch (error) {
        logger.warn("Read-only SSE disconnect reconcile failed:", error);
        return false;
      }
    },
    [currentAgentSessionIdRef, currentProjectIdRef, setMessages, t],
  );

  return {
    isLoadingHistory,
    hasMoreHistory,
    setHasMoreHistory,
    isLoadingMoreHistory,
    setIsLoadingMoreHistory,
    feedbackPendingMessageId,
    setFeedbackPendingMessageId,
    isCreatingSession,
    setIsCreatingSession,
    sessionRecoveryError,
    setSessionRecoveryError,
    currentSessionTitle,
    setCurrentSessionTitle,
    historyRequestSeqRef,
    newSessionRequestSeqRef,
    creatingSessionRef,
    sessionRecoveryBlockedRef,
    lastLoadedProjectRef,
    loadChatHistory,
    hydrateAssistantBackendMessage,
    reconcileAfterDisconnect,
    loadEarlierMessages,
    handleSubmitFeedback,
    runNewSession,
  };
}
