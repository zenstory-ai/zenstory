/**
 * React hook for streaming agent requests.
 *
 * Manages SSE connection lifecycle, epoch/project-switch cancellation fencing,
 * server stop grace period (`stop` / `whenStreamClosed`), steering session guard,
 * single-shot completion/partial finalization, and delegates segment batching to
 * `useAgentStreamSegments` and SSE callback wiring to `buildAgentStreamCallbacks`.
 *
 * A dropped connection no longer ends the round on the server. So:
 * - an unexpected drop switches to background mode (`backgroundRun`): the round stays
 *   open and the read-only run status is polled until the server reports it over;
 * - every deliberate in-app departure (stop, reset, project switch, unmount, a new
 *   stream) sends an explicit stop for a round still in flight. Closing or reloading
 *   the tab sends nothing, and the round runs to completion.
 * The generation request itself is never re-sent.
 *
 * @module hooks/useAgentStream
 */

import { useState, useCallback, useEffect, useRef } from "react";
import {
  fetchAgentRunStatus,
  generateClientRunToken,
  sendSteeringRequest,
  stopAgentRunReliably,
  streamAgentRequest,
} from "../lib/agentApi";
import { trackBackgroundRunEntered } from "../lib/agentStreamTelemetry";
import { AUTH_BEFORE_LOGOUT_EVENT } from "../lib/apiClient";
import i18n from "../lib/i18n";
import type { AgentRequest, AgentStreamState } from "../types";
import {
  BACKGROUND_IDLE_CONFIRM_INTERVAL_MS,
  BACKGROUND_IDLE_CONFIRM_WINDOW_MS,
  BACKGROUND_POLL_FAST_MS,
  BACKGROUND_POLL_FAST_WINDOW_MS,
  BACKGROUND_POLL_SLOW_MS,
  BACKGROUND_RUN_MAX_MS,
  STOP_GRACE_MS,
  STREAM_CONTENT_FLUSH_INTERVAL_MS,
  type BackgroundRunAttachment,
  type BackgroundRunState,
  type UseAgentStreamOptions,
  type UseAgentStreamReturn,
} from "./streaming/types";
import {
  buildAgentStreamCallbacks,
  surfaceStreamError,
  type StreamClosedHandle,
} from "./streaming/buildAgentStreamCallbacks";
import { useAgentStreamSegments } from "./streaming/useAgentStreamSegments";

export { STOP_GRACE_MS } from "./streaming/types";
export type {
  BackgroundRunAttachment,
  BackgroundRunConclusion,
  BackgroundRunState,
  MessageSegment,
  StreamCompletionMeta,
  UseAgentStreamOptions,
  UseAgentStreamReturn,
} from "./streaming/types";

/** A round without a connection, followed through the read-only run status. */
interface BackgroundRunControl {
  startedAt: number;
  /** The run was attached (found after a reload), not started by this tab. */
  attached: boolean;
  /** The server confirmed the run alive (running / busy) at least once. */
  wasRunning: boolean;
  /** Stands in for the connection: settled when the background run is over. */
  closed: StreamClosedHandle;
  /** Ask the status again right now (no-op while a request is in flight). */
  pollNow: () => void;
  /** Stop timers and listeners. */
  dispose: () => void;
}

function createClosedHandle(): StreamClosedHandle {
  let settleClosed: () => void = () => {};
  return {
    promise: new Promise<void>((resolve) => { settleClosed = resolve; }),
    settle: () => settleClosed(),
  };
}

const initialState: AgentStreamState = {
  isStreaming: false,
  isThinking: false,
  content: "",
  error: null,
  errorCode: null,
  retryable: false,
};

export function useAgentStream(
  projectId: string,
  options: UseAgentStreamOptions = {},
): UseAgentStreamReturn {
  const [state, setState] = useState<AgentStreamState>(initialState);
  const abortControllerRef = useRef<AbortController | null>(null);

  // Track if onComplete has been called (prevent duplicate calls)
  const onCompleteCalledRef = useRef<boolean>(false);

  // Session and parallel execution refs
  const sessionIdRef = useRef<string | null>(null);
  // 「本轮流真正拿到过 session_started」的会话 id。
  //
  // sessionIdRef 会跨轮保留（用于把 session_id 带进下一次请求实现会话延续），
  // 但 steering 只能投递给**当前正在跑**的那一轮：startStream 是同步把
  // isStreaming 置 true 的，而后端要到注册 steering 队列之后才会发 session_started。
  // 这段窗口里若拿上一轮的陈旧 session id 去 /agent/steer，必然 404。
  // 所以 canSteer 与 sendSteeringMessage 一律以本 ref 为准。
  const activeStreamSessionIdRef = useRef<string | null>(null);
  const streamEpochRef = useRef(0);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const currentProjectIdRef = useRef(projectId);
  const lastProjectIdRef = useRef(projectId);
  // X-Agent-Run-ID of the in-flight stream; needed to ask the server to stop it.
  const runIdRef = useRef<string | null>(null);
  // Client run token of the current round: stops or looks up the run before its id is known.
  const runTokenRef = useRef<string | null>(null);
  const detachAnnouncedRef = useRef(false);
  /** The server began answering this round (response headers arrived). */
  const responseStartedRef = useRef(false);
  // True from the start of a round until its terminal outcome (done, a server error frame,
  // a refusal, a local finalize after stop, or the background run concluding). While true,
  // leaving the round behind must stop it on the server.
  const runInFlightRef = useRef(false);
  const backgroundRef = useRef<BackgroundRunControl | null>(null);
  const [backgroundRun, setBackgroundRun] = useState<BackgroundRunState | null>(null);
  const stopRequestedRef = useRef(false);
  const stopFallbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [stopRequested, setStopRequested] = useState(false);
  // The in-flight request's connection: settled when the server closes it or we drop it.
  const streamClosedRef = useRef<StreamClosedHandle | null>(null);

  /** The connection was dropped on our side: nothing more will arrive from it. */
  const settleStreamClosed = useCallback(() => {
    const closed = streamClosedRef.current;
    streamClosedRef.current = null;
    closed?.settle();
  }, []);

  useEffect(() => {
    currentProjectIdRef.current = projectId;
  }, [projectId]);

  const {
    contentFlushIntervalMs,
    onStart,
    onContext: onContextOption,
    onThinking: onThinkingOption,
    onThinkingContent: onThinkingContentOption,
    onSegmentStart,
    onSegmentUpdate,
    onSegmentUpdateToolCalls,
    onSegmentEnd,
    onContent,
    onComplete,
    onError,
    onToolCall,
    onToolResult,
    onFileCreated,
    onFileContent,
    onFileContentEnd,
    onFileEditStart,
    onFileEditApplied,
    onFileEditEnd,
    onSkillMatched,
    onIterationExhausted,
    onWorkflowStopped,
    onSessionStarted,
    onSteeringReceived,
    onUnconsumedSteering,
    onHistoryCompacted,
    onQuotaRefunded,
    onBackgroundRunConcluded,
  } = options;

  // A background run can conclude minutes after it began: report it to the latest callback.
  const onBackgroundRunConcludedRef = useRef(onBackgroundRunConcluded);
  useEffect(() => {
    onBackgroundRunConcludedRef.current = onBackgroundRunConcluded;
  }, [onBackgroundRunConcluded]);

  const flushIntervalMs =
    Number.isFinite(contentFlushIntervalMs)
      ? Math.max(0, Math.floor(contentFlushIntervalMs as number))
      : STREAM_CONTENT_FLUSH_INTERVAL_MS;

  const handleContentFlushed = useCallback(
    (chunk: string, fullContent: string) => {
      setState((prev) => ({
        ...prev,
        isThinking: false,
        content: fullContent,
      }));
      onContent?.(chunk, fullContent);
    },
    [onContent],
  );

  const {
    segmentsRef,
    clearFlushTimer,
    flushPendingContent,
    clearContentBuffers,
    resetSegments,
    startContentSegment,
    appendContentText,
    markCurrentContentSegmentDone,
    finishCurrentContentSegment,
    recordToolCall,
    recordToolResult,
  } = useAgentStreamSegments({
    flushIntervalMs,
    onSegmentStart,
    onSegmentUpdate,
    onSegmentUpdateToolCalls,
    onSegmentEnd,
    onContentFlushed: handleContentFlushed,
  });

  /**
   * The round is being left behind on purpose (unmount, project switch, reset, a new
   * stream). Dropping the connection no longer ends it, so ask the server to stop it;
   * keepalive lets the request outlive the page that sent it. Nothing is sent once the
   * round reached its terminal outcome, or when stop() is already delivering a stop.
   */
  const stopRunOnDeparture = useCallback(() => {
    if (!runInFlightRef.current) return;
    runInFlightRef.current = false;
    if (stopRequestedRef.current) return;
    const agentRunId = runIdRef.current;
    const clientRunToken = runTokenRef.current;
    if (!agentRunId && !clientRunToken) return;
    void stopAgentRunReliably({ agentRunId, clientRunToken, keepalive: true });
  }, []);

  /** Stop following the background run without any terminal callback. */
  const leaveBackgroundMode = useCallback((): BackgroundRunControl | null => {
    const control = backgroundRef.current;
    if (!control) return null;
    backgroundRef.current = null;
    control.dispose();
    if (streamClosedRef.current === control.closed) streamClosedRef.current = null;
    control.closed.settle();
    setBackgroundRun(null);
    return control;
  }, []);

  /**
   * The round has no connection (it dropped, or this tab never had one): keep it open and
   * poll the read-only run status until the server reports it over, then call `surface`
   * (the round's usual error ending). A new stream, reset, project switch or unmount ends
   * the polling silently through `leaveBackgroundMode`.
   */
  const enterBackgroundMode = useCallback(
    ({ attached, surface }: { attached: boolean; surface: () => void }) => {
      leaveBackgroundMode();
      // The wrap-up timer of a stop belongs to the connection that just went away. From
      // here the round ends when the server reports it over, and is then reconciled.
      if (stopFallbackTimerRef.current) {
        clearTimeout(stopFallbackTimerRef.current);
        stopFallbackTimerRef.current = null;
      }
      const startedAt = Date.now();
      // No response headers had arrived: the request may or may not have reached the
      // server. Give it a short while to show up as running; an answer of `idle`, or no
      // answer at all (the network is down), then ends the round as a failed send. If the
      // round exists after all, the author's retry is refused as busy and the panel
      // follows it from there.
      let unconfirmed = !attached && runIdRef.current === null;
      let notAliveSince: number | null = null;
      let polling = false;
      let pollTimer: ReturnType<typeof setTimeout> | null = null;
      let capTimer: ReturnType<typeof setTimeout> | null = null;

      const control: BackgroundRunControl = {
        startedAt,
        attached,
        wasRunning: false,
        closed: createClosedHandle(),
        pollNow: () => { void poll(); },
        dispose: () => {
          if (pollTimer) clearTimeout(pollTimer);
          if (capTimer) clearTimeout(capTimer);
          document.removeEventListener("visibilitychange", onVisibilityChange);
          window.removeEventListener("online", onOnline);
        },
      };

      function conclude(outcome: "idle" | "timeout") {
        if (backgroundRef.current !== control) return;
        leaveBackgroundMode();
        onBackgroundRunConcludedRef.current?.({
          outcome,
          durationMs: Date.now() - startedAt,
          wasRunning: control.wasRunning,
          stopRequested: stopRequestedRef.current,
          attached,
        });
        surface();
      }

      async function poll() {
        if (backgroundRef.current !== control || polling) return;
        if (pollTimer) {
          clearTimeout(pollTimer);
          pollTimer = null;
        }
        if (Date.now() - startedAt >= BACKGROUND_RUN_MAX_MS) {
          conclude("timeout");
          return;
        }
        polling = true;
        // Strictly read-only: the generation request is never re-sent.
        const status = await fetchAgentRunStatus({
          agentRunId: runIdRef.current,
          clientRunToken: runTokenRef.current,
        });
        if (backgroundRef.current !== control) return;
        polling = false;

        const now = Date.now();
        let nextPollMs =
          now - startedAt < BACKGROUND_POLL_FAST_WINDOW_MS
            ? BACKGROUND_POLL_FAST_MS
            : BACKGROUND_POLL_SLOW_MS;
        if (status?.state === "idle" || (!status && unconfirmed)) {
          if (!unconfirmed) {
            conclude("idle");
            return;
          }
          notAliveSince ??= now;
          if (now - notAliveSince >= BACKGROUND_IDLE_CONFIRM_WINDOW_MS) {
            conclude("idle");
            return;
          }
          nextPollMs = BACKGROUND_IDLE_CONFIRM_INTERVAL_MS;
        } else if (status) {
          // running, or busy (finishing its cleanup, or alive in another process): keep waiting.
          notAliveSince = null;
          unconfirmed = false;
          control.wasRunning = true;
          if (status.run && !runIdRef.current) runIdRef.current = status.run.agent_run_id;
          setBackgroundRun("running");
        }
        // Unknown (network error, 5xx, 429) about a run known to exist: ask again later.
        pollTimer = setTimeout(() => { void poll(); }, nextPollMs);
      }

      const onVisibilityChange = () => {
        if (document.visibilityState === "visible") void poll();
      };
      const onOnline = () => { void poll(); };
      document.addEventListener("visibilitychange", onVisibilityChange);
      window.addEventListener("online", onOnline);
      // A status request that never returns must not hold the round open forever.
      capTimer = setTimeout(() => conclude("timeout"), BACKGROUND_RUN_MAX_MS);

      backgroundRef.current = control;
      abortControllerRef.current = null;
      // whenStreamClosed() now waits for the background run instead of the connection.
      streamClosedRef.current = control.closed;
      setBackgroundRun(attached ? "running" : "checking");
      setState((prev) => (prev.isThinking ? { ...prev, isThinking: false } : prev));
      trackBackgroundRunEntered({
        projectId: currentProjectIdRef.current,
        attached,
        hadRunId: runIdRef.current !== null,
        detachAnnounced: detachAnnouncedRef.current,
      });
      void poll();
    },
    [leaveBackgroundMode],
  );

  // Signing out is an in-app departure too, and once the tokens are cleared a stop can no
  // longer authenticate: send it while they are still there.
  useEffect(() => {
    window.addEventListener(AUTH_BEFORE_LOGOUT_EVENT, stopRunOnDeparture);
    return () => window.removeEventListener(AUTH_BEFORE_LOGOUT_EVENT, stopRunOnDeparture);
  }, [stopRunOnDeparture]);

  // Cleanup on unmount: stop a round still in flight, abort the SSE stream and invalidate
  // the epoch so no late callbacks fire, and clear pending timers.
  useEffect(() => {
    return () => {
      streamEpochRef.current += 1;
      stopRunOnDeparture();
      leaveBackgroundMode();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      settleStreamClosed();
      if (stopFallbackTimerRef.current) {
        clearTimeout(stopFallbackTimerRef.current);
        stopFallbackTimerRef.current = null;
      }
      clearFlushTimer();
    };
  }, [clearFlushTimer, leaveBackgroundMode, settleStreamClosed, stopRunOnDeparture]);

  const clearError = useCallback(() => {
    setState((prev) =>
      prev.error === null && prev.errorCode == null && !prev.retryable
        ? prev
        : { ...prev, error: null, errorCode: null, retryable: false },
    );
  }, []);

  // Prevent session_id reuse across different projects.
  useEffect(() => {
    if (lastProjectIdRef.current === projectId) {
      return;
    }

    lastProjectIdRef.current = projectId;
    streamEpochRef.current += 1;
    stopRunOnDeparture();
    leaveBackgroundMode();
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    settleStreamClosed();
    clearContentBuffers();
    sessionIdRef.current = null;
    activeStreamSessionIdRef.current = null;
    setSessionId(null);
    setState((prev) => ({
      ...prev,
      isStreaming: false,
      isThinking: false,
    }));
  }, [projectId, clearContentBuffers, leaveBackgroundMode, settleStreamClosed, stopRunOnDeparture]);

  /**
   * Send a steering message to the active session.
   */
  const sendSteeringMessage = useCallback(async (message: string) => {
    // 只认本轮流已确认的 session id：用陈旧 id 投递必然 404，
    // 而调用方（MessageInput）会因为「已发送」而清空输入框，造成用户输入丢失。
    const currentSessionId = activeStreamSessionIdRef.current;
    if (!currentSessionId) {
      throw new Error("No active session for steering");
    }

    await sendSteeringRequest(currentSessionId, message);
  }, []);

  /**
   * Reset state to initial values.
   */
  const reset = useCallback(() => {
    streamEpochRef.current += 1;
    stopRunOnDeparture();
    leaveBackgroundMode();
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    settleStreamClosed();
    resetSegments();
    setState(initialState);
    sessionIdRef.current = null;
    activeStreamSessionIdRef.current = null;
    setSessionId(null);
    onCompleteCalledRef.current = false;
  }, [leaveBackgroundMode, resetSegments, settleStreamClosed, stopRunOnDeparture]);

  /**
   * 非正常终止的统一收尾通道（取消 / SSE error / 反向代理掐断空闲连接）。
   * 复用 onCompleteCalledRef，保证一轮流至多提交一次（done 已提交过就不再补发）。
   */
  const finalizeStream = useCallback(() => {
    if (onCompleteCalledRef.current) return;
    onCompleteCalledRef.current = true;
    onComplete?.(segmentsRef.current, {
      partial: true,
      sessionId: activeStreamSessionIdRef.current ?? undefined,
    });
  }, [onComplete, segmentsRef]);

  /**
   * End the round locally: drop the connection (or stop following the background run)
   * and commit what was received. Only reached through stop(), which has already sent
   * the server stop.
   */
  const cancel = useCallback(() => {
    streamEpochRef.current += 1;
    runInFlightRef.current = false;
    const background = leaveBackgroundMode();
    if (background) {
      onBackgroundRunConcludedRef.current?.({
        outcome: "local",
        durationMs: Date.now() - background.startedAt,
        wasRunning: background.wasRunning,
        stopRequested: stopRequestedRef.current,
        attached: background.attached,
      });
    }
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    settleStreamClosed();
    if (stopFallbackTimerRef.current) {
      clearTimeout(stopFallbackTimerRef.current);
      stopFallbackTimerRef.current = null;
    }
    setStopRequested(false);
    // Flush what we already received so the UI doesn't "lose" the last chunk.
    flushPendingContent();
    clearFlushTimer();
    finishCurrentContentSegment();

    setState((prev) => ({
      ...prev,
      isStreaming: false,
      isThinking: false,
    }));

    // abort 之后 fetch 侧只会抛 AbortError 并被忽略，不会再有任何回调，
    // 所以必须在这里主动补发终止回调（不经过 isStaleEvent，epoch 已自增也不受影响）。
    finalizeStream();
  }, [
    clearFlushTimer,
    finalizeStream,
    finishCurrentContentSegment,
    flushPendingContent,
    leaveBackgroundMode,
    settleStreamClosed,
  ]);

  /**
   * Author pressed stop. The stop always goes to the server (re-sent in the background
   * until it arrives), because dropping the connection no longer ends the run.
   * - Connection open: the server ends the run on the stream (stop card + done, and
   *   quota_refunded when nothing was produced), so keep reading it; drop the connection
   *   only when the stop did not reach a running round or the server does not wrap up
   *   within STOP_GRACE_MS.
   * - Background mode: stay in 正在停止… and keep polling; the round concludes when the
   *   server reports it over.
   * - Run id not known yet (no response headers): stop by run token, then drop the connection.
   * A second press while stopping ends the round locally right away.
   */
  const stop = useCallback(async (options?: { keepFileIds?: string[]; keepalive?: boolean }) => {
    // The round already ended (done arrived, e.g. while the editor was saving before the
    // stop): there is nothing to stop. Asking /stop or arming the fallback would only
    // cancel the finished stream and drop the frames that still follow done.
    if (onCompleteCalledRef.current) return;
    const agentRunId = runIdRef.current;
    const clientRunToken = runTokenRef.current;
    if (stopRequestedRef.current || (!agentRunId && !clientRunToken)) {
      cancel();
      return;
    }
    stopRequestedRef.current = true;
    setStopRequested(true);
    const epoch = streamEpochRef.current;
    const firstAttempt = stopAgentRunReliably({
      agentRunId,
      clientRunToken,
      keepFileIds: options?.keepFileIds ?? [],
      ...(options?.keepalive ? { keepalive: true } : {}),
    });

    const background = backgroundRef.current;
    if (background) {
      const result = await firstAttempt;
      // The server answered: the run ends shortly (or already has), so ask its status now.
      if (result !== "failed" && backgroundRef.current === background) background.pollNow();
      return;
    }
    if (!agentRunId) {
      // The server applies a stop by token when the run registers; nothing will arrive
      // on this connection that is worth waiting for.
      cancel();
      return;
    }
    const dropConnection = () => {
      if (streamEpochRef.current === epoch) cancel();
    };
    if (!detachAnnouncedRef.current) {
      // This server ends a round whose connection drops: dropping it is a safe fallback.
      stopFallbackTimerRef.current = setTimeout(dropConnection, STOP_GRACE_MS);
      const result = await firstAttempt;
      if (result !== "recorded") dropConnection();
      return;
    }
    // This server keeps the round running without its connection, so dropping it stops
    // nothing. Only give up on the connection once the server has answered the stop.
    const result = await firstAttempt;
    if (streamEpochRef.current !== epoch) return;
    const followed = backgroundRef.current;
    if (followed) {
      // The connection dropped while the stop was on its way: the round is followed by its
      // status now, and ending it here would skip looking for what it left behind.
      if (result !== "failed") followed.pollNow();
      return;
    }
    if (result === "recorded") {
      stopFallbackTimerRef.current = setTimeout(dropConnection, STOP_GRACE_MS);
    } else if (result === "not_running") {
      dropConnection();
    }
    // failed: the stop is re-sent in the background and the round is still running. Keep
    // reading (正在停止…); if the connection drops too, the round is followed by its status.
  }, [cancel]);

  const whenStreamClosed = useCallback((timeoutMs: number = STOP_GRACE_MS) => {
    const closed = streamClosedRef.current;
    if (!closed) return Promise.resolve();
    return new Promise<void>((resolve) => {
      // Bounded: a server that never closes the stream after done must not hold the caller.
      const timer = setTimeout(resolve, timeoutMs);
      void closed.promise.then(() => {
        clearTimeout(timer);
        resolve();
      });
    });
  }, []);

  // The round ended (done / error / stop card): the stop has been honoured.
  useEffect(() => {
    if (state.isStreaming || !stopFallbackTimerRef.current) return;
    clearTimeout(stopFallbackTimerRef.current);
    stopFallbackTimerRef.current = null;
  }, [state.isStreaming]);

  /**
   * Start a streaming request.
   */
  const startStream = useCallback(
    (request: Omit<AgentRequest, "project_id">) => {
      const streamProjectId = projectId;
      const streamEpoch = ++streamEpochRef.current;
      currentProjectIdRef.current = streamProjectId;

      // Cancel any existing stream (a round still in flight is stopped on the server)
      stopRunOnDeparture();
      leaveBackgroundMode();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      settleStreamClosed();
      const closed = createClosedHandle();
      streamClosedRef.current = closed;
      const clientRunToken = generateClientRunToken();
      runIdRef.current = null;
      runTokenRef.current = clientRunToken;
      detachAnnouncedRef.current = false;
      responseStartedRef.current = false;
      runInFlightRef.current = true;
      stopRequestedRef.current = false;
      if (stopFallbackTimerRef.current) {
        clearTimeout(stopFallbackTimerRef.current);
        stopFallbackTimerRef.current = null;
      }
      setStopRequested(false);

      resetSegments();
      setState({
        ...initialState,
        isStreaming: true,
        isThinking: true,
      });
      onCompleteCalledRef.current = false;
      // 本轮的 session 尚未确认：在收到 session_started 之前不允许 steering，
      // 否则会拿上一轮的陈旧 session id 去请求并稳定 404。
      // 注意 sessionIdRef 不能清（它负责把 session_id 带进请求实现会话延续）。
      activeStreamSessionIdRef.current = null;
      setSessionId(null);

      onStart?.();

      const isStaleEvent = () =>
        streamEpoch !== streamEpochRef.current
        || currentProjectIdRef.current !== streamProjectId;

      abortControllerRef.current = streamAgentRequest(
        {
          project_id: streamProjectId,
          message: request.message,
          session_id: request.session_id ?? sessionIdRef.current ?? undefined,
          selected_text: request.selected_text,
          ui_action: request.ui_action,
          metadata: request.metadata,
          selected_skill_ids: request.selected_skill_ids,
        },
        buildAgentStreamCallbacks({
          isStaleEvent,
          closed,
          streamClosedRef,
          runIdRef,
          detachAnnouncedRef,
          responseStartedRef,
          runInFlightRef,
          deferUnexpectedDisconnect: (surface) => {
            // This server answered without saying it keeps rounds running, so it ends a
            // round when its connection drops: the round is over, end it now as before.
            // The same goes for a stop already asked for. Only a server that keeps rounds
            // running (or one that never answered) leaves the round's fate to be checked.
            if (
              !detachAnnouncedRef.current &&
              (responseStartedRef.current || stopRequestedRef.current)
            ) {
              return false;
            }
            enterBackgroundMode({ attached: false, surface });
            return true;
          },
          sessionIdRef,
          activeStreamSessionIdRef,
          onCompleteCalledRef,
          setSessionId,
          setState,
          segments: {
            segmentsRef,
            flushPendingContent,
            startContentSegment,
            appendContentText,
            markCurrentContentSegmentDone,
            finishCurrentContentSegment,
            recordToolCall,
            recordToolResult,
          },
          finalizeStream,
          callbacks: {
            onContext: onContextOption,
            onThinking: onThinkingOption,
            onThinkingContent: onThinkingContentOption,
            onComplete,
            onError,
            onToolCall,
            onToolResult,
            onFileCreated,
            onFileContent,
            onFileContentEnd,
            onFileEditStart,
            onFileEditApplied,
            onFileEditEnd,
            onSkillMatched,
            onIterationExhausted,
            onWorkflowStopped,
            onSessionStarted,
            onSteeringReceived,
            onUnconsumedSteering,
            onHistoryCompacted,
            onQuotaRefunded,
          },
        }),
        { clientRunToken },
      );
      return clientRunToken;
    },
    [
      projectId,
      enterBackgroundMode,
      leaveBackgroundMode,
      stopRunOnDeparture,
      onStart,
      onComplete,
      onError,
      onToolCall,
      onToolResult,
      onFileCreated,
      onFileContent,
      onFileContentEnd,
      onFileEditStart,
      onFileEditApplied,
      onFileEditEnd,
      onSkillMatched,
      onIterationExhausted,
      onWorkflowStopped,
      onSessionStarted,
      onSteeringReceived,
      onUnconsumedSteering,
      onHistoryCompacted,
      onQuotaRefunded,
      onThinkingOption,
      onThinkingContentOption,
      onContextOption,
      appendContentText,
      finalizeStream,
      finishCurrentContentSegment,
      flushPendingContent,
      markCurrentContentSegmentDone,
      recordToolCall,
      recordToolResult,
      resetSegments,
      segmentsRef,
      settleStreamClosed,
      startContentSegment,
    ],
  );

  /**
   * Follow a server run this tab did not start (found after a reload). Consumers see a
   * stream start (onStart, isStreaming, fresh segments, steering on the run's session),
   * but no request is made: the run is only polled until the server reports it over, and
   * then ends like a dropped connection so the caller reconciles from history.
   */
  const attachBackgroundRun = useCallback(
    (run: BackgroundRunAttachment) => {
      streamEpochRef.current += 1;
      currentProjectIdRef.current = projectId;

      stopRunOnDeparture();
      leaveBackgroundMode();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      settleStreamClosed();
      runIdRef.current = run.agentRunId;
      runTokenRef.current = run.clientRunToken ?? null;
      detachAnnouncedRef.current = true;
      responseStartedRef.current = true;
      runInFlightRef.current = true;
      // A stop already on its way (sent before a reload or a project switch) keeps showing.
      const stopAlreadyRequested = run.stopRequested === true;
      stopRequestedRef.current = stopAlreadyRequested;
      if (stopFallbackTimerRef.current) {
        clearTimeout(stopFallbackTimerRef.current);
        stopFallbackTimerRef.current = null;
      }
      setStopRequested(stopAlreadyRequested);

      resetSegments();
      setState({ ...initialState, isStreaming: true, isThinking: false });
      onCompleteCalledRef.current = false;
      const runSessionId = run.sessionId ?? null;
      if (runSessionId) sessionIdRef.current = runSessionId;
      // The run registered its steering queue long ago: steering works without a connection.
      activeStreamSessionIdRef.current = runSessionId;
      setSessionId(runSessionId);

      onStart?.();

      enterBackgroundMode({
        attached: true,
        surface: () =>
          surfaceStreamError(
            {
              segments: { flushPendingContent, finishCurrentContentSegment },
              setState,
              runInFlightRef,
              onError,
              finalizeStream,
            },
            i18n.t("chat:stream.connectionInterrupted"),
            "STREAM_CLOSED",
            true,
          ),
      });
    },
    [
      projectId,
      enterBackgroundMode,
      finalizeStream,
      finishCurrentContentSegment,
      flushPendingContent,
      leaveBackgroundMode,
      onError,
      onStart,
      resetSegments,
      settleStreamClosed,
      stopRunOnDeparture,
    ],
  );

  return {
    state,
    startStream,
    stop,
    isStopping: stopRequested && state.isStreaming,
    reset,
    backgroundRun,
    attachBackgroundRun,
    whenStreamClosed,
    isStreaming: state.isStreaming,
    isThinking: state.isThinking,
    error: state.error,
    errorCode: state.errorCode ?? null,
    clearError,
    retryable: state.retryable,
    sessionId,
    sendSteeringMessage,
  };
}
