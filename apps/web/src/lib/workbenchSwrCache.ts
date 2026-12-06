import type { File, FileTreeNode, Project } from "../types";

export const WORKBENCH_SWR_SCHEMA = 2 as const;
const LEGACY_WORKBENCH_SWR_SCHEMA = 1 as const;
export const WORKBENCH_SWR_PREFIX = "zenstory:workbench-swr:v2:";
export const WORKBENCH_SWR_FILE_PREFIX = "zenstory:workbench-swr-file:v2:";
export const LEGACY_WORKBENCH_SWR_PREFIX = "zenstory:workbench-swr:v1:";
export const WORKBENCH_SWR_TTL_MS = 15 * 60 * 1000;
export const MAX_WORKBENCH_SWR_ENTRY_CHARS = 350_000;
export const MAX_WORKBENCH_SWR_PROJECTS = 4;

export const AUTH_SESSION_USER_SCHEMA = 1 as const;
export const AUTH_SESSION_USER_KEY = "zenstory:auth-session-user:v1";
export const AUTH_SESSION_USER_MAX_AGE_MS = 24 * 60 * 60 * 1000;

export const ONBOARDING_CLEAR_SCHEMA = 1 as const;
export const ONBOARDING_CLEAR_KEY = "zenstory:onboarding-not-required:v1";
export const ONBOARDING_CLEAR_MAX_AGE_MS = 24 * 60 * 60 * 1000;

export interface WorkbenchSwrPayload {
  project: Project;
  files: FileTreeNode[];
  initial_file: File | null;
}

export interface WorkbenchSwrEntry extends WorkbenchSwrPayload {
  schema: typeof WORKBENCH_SWR_SCHEMA;
  userId: string;
  projectId: string;
  cachedAt: number;
}

interface WorkbenchSwrTreeEntry {
  schema: typeof WORKBENCH_SWR_SCHEMA;
  userId: string;
  projectId: string;
  cachedAt: number;
  project: Project;
  files: FileTreeNode[];
}

interface WorkbenchSwrFileEntry {
  schema: typeof WORKBENCH_SWR_SCHEMA;
  userId: string;
  projectId: string;
  cachedAt: number;
  initial_file: File;
}

interface LegacyWorkbenchSwrEntry extends WorkbenchSwrPayload {
  schema: typeof LEGACY_WORKBENCH_SWR_SCHEMA;
  userId: string;
  projectId: string;
  cachedAt: number;
}

interface AuthSessionUserEnvelope<TUser> {
  schema: typeof AUTH_SESSION_USER_SCHEMA;
  savedAt: number;
  user: TUser;
}

function getSessionStorage(): Storage | null {
  try {
    return typeof window !== "undefined" ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

function scopedSuffix(userId: string, projectId: string): string {
  return `${encodeURIComponent(userId)}:${encodeURIComponent(projectId)}`;
}

export function getWorkbenchSwrKey(userId: string, projectId: string): string {
  return `${WORKBENCH_SWR_PREFIX}${scopedSuffix(userId, projectId)}`;
}

export function getWorkbenchSwrFileKey(userId: string, projectId: string): string {
  return `${WORKBENCH_SWR_FILE_PREFIX}${scopedSuffix(userId, projectId)}`;
}

function getLegacyWorkbenchSwrKey(userId: string, projectId: string): string {
  return `${LEGACY_WORKBENCH_SWR_PREFIX}${scopedSuffix(userId, projectId)}`;
}

function isValidProject(value: unknown, projectId: string): value is Project {
  return Boolean(
    value &&
    typeof value === "object" &&
    (value as Project).id === projectId &&
    typeof (value as Project).name === "string",
  );
}

function isValidInitialFile(value: unknown, projectId: string): value is File | null {
  if (value === null) return true;
  if (!value || typeof value !== "object") return false;
  const candidate = value as Partial<File>;
  return (
    typeof candidate.id === "string" &&
    candidate.id.length > 0 &&
    candidate.project_id === projectId &&
    typeof candidate.title === "string" &&
    typeof candidate.content === "string" &&
    typeof candidate.updated_at === "string" &&
    candidate.updated_at.length > 0
  );
}

function readWorkbenchSwrFileEntry(
  storage: Storage,
  userId: string,
  projectId: string,
  now: number,
): WorkbenchSwrFileEntry | null {
  const fileKey = getWorkbenchSwrFileKey(userId, projectId);
  let raw: string | null = null;
  try {
    raw = storage.getItem(fileKey);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<WorkbenchSwrFileEntry>;
    if (
      parsed.schema !== WORKBENCH_SWR_SCHEMA ||
      parsed.userId !== userId ||
      parsed.projectId !== projectId ||
      typeof parsed.cachedAt !== "number" ||
      !Number.isFinite(parsed.cachedAt) ||
      now - parsed.cachedAt > WORKBENCH_SWR_TTL_MS ||
      !parsed.initial_file ||
      !isValidInitialFile(parsed.initial_file, projectId)
    ) {
      try {
        storage.removeItem(fileKey);
      } catch {
        // Ignore storage errors.
      }
      return null;
    }
    return {
      schema: WORKBENCH_SWR_SCHEMA,
      userId,
      projectId,
      cachedAt: parsed.cachedAt,
      initial_file: parsed.initial_file,
    };
  } catch {
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
    return null;
  }
}

export function readWorkbenchSwr(
  userId: string | null | undefined,
  projectId: string | null | undefined,
  now: number = Date.now(),
): WorkbenchSwrEntry | null {
  if (!userId || !projectId) return null;
  const storage = getSessionStorage();
  if (!storage) return null;
  const treeKey = getWorkbenchSwrKey(userId, projectId);
  const fileKey = getWorkbenchSwrFileKey(userId, projectId);
  let raw: string | null = null;
  try {
    raw = storage.getItem(treeKey);
  } catch {
    return null;
  }

  if (raw) {
    try {
      const parsed = JSON.parse(raw) as Partial<WorkbenchSwrTreeEntry>;
      if (
        parsed.schema !== WORKBENCH_SWR_SCHEMA ||
        parsed.userId !== userId ||
        parsed.projectId !== projectId ||
        typeof parsed.cachedAt !== "number" ||
        !Number.isFinite(parsed.cachedAt) ||
        now - parsed.cachedAt > WORKBENCH_SWR_TTL_MS ||
        !isValidProject(parsed.project, projectId) ||
        !Array.isArray(parsed.files)
      ) {
        try {
          storage.removeItem(treeKey);
          storage.removeItem(fileKey);
        } catch {
          // Ignore storage errors.
        }
        return null;
      }
      const fileEntry = readWorkbenchSwrFileEntry(storage, userId, projectId, now);
      const initialFile = fileEntry?.initial_file ?? null;
      const syncedFiles = initialFile
        ? updateTreeNodeTitleIterative(parsed.files, initialFile.id, initialFile.title)
        : parsed.files;
      return {
        schema: WORKBENCH_SWR_SCHEMA,
        userId,
        projectId,
        cachedAt: parsed.cachedAt,
        project: parsed.project,
        files: syncedFiles,
        initial_file: initialFile,
      };
    } catch {
      try {
        storage.removeItem(treeKey);
        storage.removeItem(fileKey);
      } catch {
        // Ignore storage errors.
      }
      return null;
    }
  }

  // Fallback read + cleanup for legacy v1 combined entries.
  const legacyKey = getLegacyWorkbenchSwrKey(userId, projectId);
  let legacyRaw: string | null = null;
  try {
    legacyRaw = storage.getItem(legacyKey);
  } catch {
    return null;
  }
  if (!legacyRaw) return null;
  try {
    const parsed = JSON.parse(legacyRaw) as Partial<LegacyWorkbenchSwrEntry>;
    if (
      parsed.schema !== LEGACY_WORKBENCH_SWR_SCHEMA ||
      parsed.userId !== userId ||
      parsed.projectId !== projectId ||
      typeof parsed.cachedAt !== "number" ||
      !Number.isFinite(parsed.cachedAt) ||
      now - parsed.cachedAt > WORKBENCH_SWR_TTL_MS ||
      !isValidProject(parsed.project, projectId) ||
      !Array.isArray(parsed.files) ||
      !isValidInitialFile(parsed.initial_file ?? null, projectId)
    ) {
      try {
        storage.removeItem(legacyKey);
      } catch {
        // Ignore storage errors.
      }
      return null;
    }
    return {
      schema: WORKBENCH_SWR_SCHEMA,
      userId,
      projectId,
      cachedAt: parsed.cachedAt,
      project: parsed.project,
      files: parsed.files,
      initial_file: parsed.initial_file ?? null,
    };
  } catch {
    try {
      storage.removeItem(legacyKey);
    } catch {
      // Ignore storage errors.
    }
    return null;
  }
}

function pruneWorkbenchSwrEntries(storage: Storage, keepTreeKey: string): void {
  try {
    const entries: Array<{ key: string; fileKey: string | null; cachedAt: number }> = [];
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (!key || key === keepTreeKey) continue;
      if (key.startsWith(LEGACY_WORKBENCH_SWR_PREFIX)) {
        entries.push({ key, fileKey: null, cachedAt: 0 });
        continue;
      }
      if (!key.startsWith(WORKBENCH_SWR_PREFIX)) continue;
      let cachedAt = 0;
      try {
        const parsed = JSON.parse(storage.getItem(key) || "{}") as { cachedAt?: unknown };
        if (typeof parsed.cachedAt === "number" && Number.isFinite(parsed.cachedAt)) {
          cachedAt = parsed.cachedAt;
        }
      } catch {
        cachedAt = 0;
      }
      const suffix = key.slice(WORKBENCH_SWR_PREFIX.length);
      entries.push({
        key,
        fileKey: `${WORKBENCH_SWR_FILE_PREFIX}${suffix}`,
        cachedAt,
      });
    }
    entries.sort((a, b) => a.cachedAt - b.cachedAt);
    const excess = entries.length + 1 - MAX_WORKBENCH_SWR_PROJECTS;
    for (let i = 0; i < excess; i += 1) {
      storage.removeItem(entries[i].key);
      const entryFileKey = entries[i].fileKey;
      if (entryFileKey) {
        storage.removeItem(entryFileKey);
      }
    }
  } catch {
    // Ignore storage errors.
  }
}

export function writeWorkbenchSwr(
  userId: string | null | undefined,
  projectId: string | null | undefined,
  payload: WorkbenchSwrPayload,
  now: number = Date.now(),
): boolean {
  if (!userId || !projectId) return false;
  if (!isValidProject(payload.project, projectId) || !Array.isArray(payload.files)) return false;
  const storage = getSessionStorage();
  if (!storage) return false;

  const treeKey = getWorkbenchSwrKey(userId, projectId);
  const fileKey = getWorkbenchSwrFileKey(userId, projectId);
  const treeEntry: WorkbenchSwrTreeEntry = {
    schema: WORKBENCH_SWR_SCHEMA,
    userId,
    projectId,
    cachedAt: now,
    project: payload.project,
    files: payload.files,
  };

  const treeSerialized = JSON.stringify(treeEntry);
  if (treeSerialized.length > MAX_WORKBENCH_SWR_ENTRY_CHARS) {
    return false;
  }

  pruneWorkbenchSwrEntries(storage, treeKey);
  try {
    storage.setItem(treeKey, treeSerialized);
    storage.removeItem(getLegacyWorkbenchSwrKey(userId, projectId));
  } catch {
    // Storage quota full or unavailable; never throw or claim draft protection.
    return false;
  }

  const validFile =
    payload.initial_file && isValidInitialFile(payload.initial_file, projectId)
      ? payload.initial_file
      : null;

  if (!validFile) {
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
    return true;
  }

  const fileEntry: WorkbenchSwrFileEntry = {
    schema: WORKBENCH_SWR_SCHEMA,
    userId,
    projectId,
    cachedAt: now,
    initial_file: validFile,
  };
  const fileSerialized = JSON.stringify(fileEntry);
  if (fileSerialized.length > MAX_WORKBENCH_SWR_ENTRY_CHARS) {
    // Drop a huge manuscript body from the SWR file entry so project + file tree still paint instantly.
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
    return true;
  }

  try {
    storage.setItem(fileKey, fileSerialized);
  } catch {
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
  }
  return true;
}

export function removeWorkbenchSwr(
  userId: string | null | undefined,
  projectId: string | null | undefined,
): void {
  if (!userId || !projectId) return;
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.removeItem(getWorkbenchSwrKey(userId, projectId));
    storage.removeItem(getWorkbenchSwrFileKey(userId, projectId));
    storage.removeItem(getLegacyWorkbenchSwrKey(userId, projectId));
  } catch {
    // Ignore storage access errors.
  }
}

function updateTreeNodeTitleIterative(nodes: FileTreeNode[], fileId: string, title: string): FileTreeNode[] {
  let changed = false;
  const cloneNode = (node: FileTreeNode): FileTreeNode => ({
    ...node,
    children: node.children ? [...node.children] : [],
  });
  const rootCopy = nodes.map(cloneNode);
  const stack: FileTreeNode[] = [...rootCopy];
  while (stack.length > 0) {
    const node = stack.pop()!;
    if (node.id === fileId && node.title !== title) {
      node.title = title;
      changed = true;
    }
    if (node.children && node.children.length > 0) {
      node.children = node.children.map(cloneNode);
      for (const child of node.children) {
        stack.push(child);
      }
    }
  }
  return changed ? rootCopy : nodes;
}

/**
 * Update ONLY the active-file SWR key without reading, parsing, cloning, or
 * rewriting the potentially large project+tree SWR entry on every save.
 */
export function updateWorkbenchSwrInitialFile(
  userId: string | null | undefined,
  projectId: string | null | undefined,
  file: File | null,
  now: number = Date.now(),
): void {
  if (!userId || !projectId) return;
  const storage = getSessionStorage();
  if (!storage) return;

  const treeKey = getWorkbenchSwrKey(userId, projectId);
  const fileKey = getWorkbenchSwrFileKey(userId, projectId);

  const existingFile = readWorkbenchSwrFileEntry(storage, userId, projectId, now);
  if (!existingFile) {
    let hasTreeEntry = false;
    try {
      hasTreeEntry = storage.getItem(treeKey) !== null;
    } catch {
      return;
    }
    if (!hasTreeEntry) return;
  }

  const validFile = file && isValidInitialFile(file, projectId) ? file : null;
  if (!validFile) {
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
    return;
  }

  const fileEntry: WorkbenchSwrFileEntry = {
    schema: WORKBENCH_SWR_SCHEMA,
    userId,
    projectId,
    cachedAt: existingFile?.cachedAt ?? now,
    initial_file: validFile,
  };
  const serialized = JSON.stringify(fileEntry);
  if (serialized.length > MAX_WORKBENCH_SWR_ENTRY_CHARS) {
    // Never leave stale pre-save content behind if the updated file cannot be stored.
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
    return;
  }

  try {
    storage.setItem(fileKey, serialized);
  } catch {
    // Never leave stale pre-save content behind if storage quota is full.
    try {
      storage.removeItem(fileKey);
    } catch {
      // Ignore storage errors.
    }
  }
}

export function invalidateWorkbenchSwrInitialFile(
  userId: string | null | undefined,
  projectId: string | null | undefined,
  fileId?: string,
): void {
  if (!userId || !projectId) return;
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.removeItem(getLegacyWorkbenchSwrKey(userId, projectId));
  } catch {
    // Ignore storage errors.
  }
  const existingFile = readWorkbenchSwrFileEntry(storage, userId, projectId, Date.now());
  if (!existingFile) return;
  if (fileId && existingFile.initial_file.id !== fileId) return;
  try {
    storage.removeItem(getWorkbenchSwrFileKey(userId, projectId));
  } catch {
    // Ignore storage errors.
  }
}

export function clearWorkbenchSwrCache(): void {
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    const keysToRemove: string[] = [];
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (
        key &&
        (key.startsWith(WORKBENCH_SWR_PREFIX) ||
          key.startsWith(WORKBENCH_SWR_FILE_PREFIX) ||
          key.startsWith(LEGACY_WORKBENCH_SWR_PREFIX))
      ) {
        keysToRemove.push(key);
      }
    }
    for (const key of keysToRemove) {
      storage.removeItem(key);
    }
    storage.removeItem(ONBOARDING_CLEAR_KEY);
  } catch {
    // Ignore storage access errors.
  }
}

interface OnboardingClearEnvelope {
  schema: typeof ONBOARDING_CLEAR_SCHEMA;
  userId: string;
  cachedAt: number;
}

export function readOnboardingNotRequiredCache(
  userId: string | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!userId) return false;
  const storage = getSessionStorage();
  if (!storage) return false;
  try {
    const raw = storage.getItem(ONBOARDING_CLEAR_KEY);
    if (!raw) return false;
    const parsed = JSON.parse(raw) as Partial<OnboardingClearEnvelope>;
    if (
      parsed.schema !== ONBOARDING_CLEAR_SCHEMA ||
      parsed.userId !== userId ||
      typeof parsed.cachedAt !== "number" ||
      !Number.isFinite(parsed.cachedAt) ||
      now - parsed.cachedAt > ONBOARDING_CLEAR_MAX_AGE_MS
    ) {
      storage.removeItem(ONBOARDING_CLEAR_KEY);
      return false;
    }
    return true;
  } catch {
    try {
      storage.removeItem(ONBOARDING_CLEAR_KEY);
    } catch {
      // Ignore storage errors.
    }
    return false;
  }
}

export function writeOnboardingNotRequiredCache(
  userId: string | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!userId) return false;
  const storage = getSessionStorage();
  if (!storage) return false;
  try {
    const envelope: OnboardingClearEnvelope = {
      schema: ONBOARDING_CLEAR_SCHEMA,
      userId,
      cachedAt: now,
    };
    storage.setItem(ONBOARDING_CLEAR_KEY, JSON.stringify(envelope));
    return true;
  } catch {
    return false;
  }
}

export function clearOnboardingNotRequiredCache(): void {
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.removeItem(ONBOARDING_CLEAR_KEY);
  } catch {
    // Ignore storage access errors.
  }
}

export function writeAuthSessionUserSnapshot<TUser extends { id: string }>(
  user: TUser | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!user || typeof user.id !== "string" || !user.id) return false;
  const storage = getSessionStorage();
  if (!storage) return false;
  try {
    const envelope: AuthSessionUserEnvelope<TUser> = {
      schema: AUTH_SESSION_USER_SCHEMA,
      savedAt: now,
      user,
    };
    storage.setItem(AUTH_SESSION_USER_KEY, JSON.stringify(envelope));
    return true;
  } catch {
    return false;
  }
}

export function readAuthSessionUserSnapshot<TUser extends { id: string; username: string; email: string }>(
  now: number = Date.now(),
): TUser | null {
  const storage = getSessionStorage();
  if (!storage) return null;
  let raw: string | null = null;
  try {
    raw = storage.getItem(AUTH_SESSION_USER_KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<AuthSessionUserEnvelope<Partial<TUser>>>;
    const candidate = parsed.user;
    if (
      parsed.schema !== AUTH_SESSION_USER_SCHEMA ||
      typeof parsed.savedAt !== "number" ||
      !Number.isFinite(parsed.savedAt) ||
      now - parsed.savedAt > AUTH_SESSION_USER_MAX_AGE_MS ||
      !candidate ||
      typeof candidate !== "object" ||
      typeof candidate.id !== "string" ||
      !candidate.id ||
      typeof candidate.username !== "string" ||
      typeof candidate.email !== "string"
    ) {
      try {
        storage.removeItem(AUTH_SESSION_USER_KEY);
      } catch {
        // Ignore storage errors.
      }
      return null;
    }
    return candidate as TUser;
  } catch {
    try {
      storage.removeItem(AUTH_SESSION_USER_KEY);
    } catch {
      // Ignore storage errors.
    }
    return null;
  }
}

export function clearAuthSessionUserSnapshot(): void {
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.removeItem(AUTH_SESSION_USER_KEY);
  } catch {
    // Ignore storage access errors.
  }
}
