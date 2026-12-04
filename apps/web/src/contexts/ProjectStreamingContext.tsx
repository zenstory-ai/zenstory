/* eslint-disable react-refresh/only-export-components */
import { createContext, useContext, useSyncExternalStore } from 'react';

export interface ProjectStreamingStore {
  getSnapshot: () => string;
  subscribe: (listener: () => void) => () => void;
  setContent: (next: string) => void;
}

export function createProjectStreamingStore(): ProjectStreamingStore {
  let value = '';
  const listeners = new Set<() => void>();

  return {
    getSnapshot: () => value,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setContent: (next: string) => {
      if (next === value) return;
      value = next;
      for (const listener of listeners) {
        listener();
      }
    },
  };
}

export const ProjectStreamingContext = createContext<ProjectStreamingStore | null>(null);

const NOOP_SUBSCRIBE = () => () => {};

/**
 * Subscribe to the active AI file streaming content without subscribing to
 * the full ProjectContext or forcing unrelated workbench panes to re-render
 * on every 40ms stream flush.
 *
 * Falls back to `fallbackContent` when rendered outside `ProjectProvider`
 * (for example, in unit tests that mock `useProject()` directly).
 */
export function useProjectStreaming(fallbackContent = ''): string {
  const store = useContext(ProjectStreamingContext);
  const liveContent = useSyncExternalStore(
    store ? store.subscribe : NOOP_SUBSCRIBE,
    store ? store.getSnapshot : () => fallbackContent,
    () => fallbackContent,
  );
  return store ? liveContent : fallbackContent;
}
