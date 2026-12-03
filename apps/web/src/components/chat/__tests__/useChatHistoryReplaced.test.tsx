import { act, renderHook } from "@testing-library/react";
import { QueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { describe, expect, it, vi } from "vitest";

vi.mock("../../../lib/chatApi", async (original) => ({
  ...(await original<typeof import("../../../lib/chatApi")>()),
  createNewSession: vi.fn(async () => ({ id: "session-new", title: null })),
}));

import { useChatHistory } from "../useChatHistory";

describe("useChatHistory onHistoryReplaced", () => {
  it("fires when a new session replaces the visible history", async () => {
    const onHistoryReplaced = vi.fn();
    const setMessages = vi.fn();
    const { result } = renderHook(() =>
      useChatHistory({
        currentProjectIdRef: { current: "project-1" },
        userId: "user-1",
        queryClient: new QueryClient(),
        t: ((key: string) => key) as unknown as TFunction,
        setMessages,
        currentAgentSessionIdRef: { current: "session-old" },
        setSuggestionDisplayState: vi.fn(),
        onResetScrollForError: vi.fn(),
        onHistoryReplaced,
      }),
    );

    await act(async () => {
      await result.current.runNewSession({
        projectId: "project-1",
        setStarterProjectId: vi.fn(),
        resetSuggestionsForNewRound: vi.fn(),
        resetPendingContextClears: vi.fn(),
        resetScrollState: vi.fn(),
        clearStreamItems: vi.fn(),
        clearMatchedSkills: vi.fn(),
        resetStream: vi.fn(),
        clearQuotaAndStop: vi.fn(),
        requestInitialSuggestions: vi.fn(async () => {}),
      });
    });

    expect(setMessages).toHaveBeenCalledWith([]);
    expect(onHistoryReplaced).toHaveBeenCalledTimes(1);
  });
});
