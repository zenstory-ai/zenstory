/** Confirmed removals fence stale editor reads and delayed save/cleanup work. */
export const FILE_REMOVED_EVENT = "zenstory:file-removed";
export interface FileRemovedDetail { projectId: string; fileId: string }
const removed = new Set<string>();
const key = (projectId: string, fileId: string) => `${projectId}:${fileId}`;
export function isFileRemoved(projectId: string | null | undefined, fileId: string | null | undefined): boolean {
  return !!projectId && !!fileId && removed.has(key(projectId, fileId));
}
export function clearFileRemoved(projectId: string, fileId: string): void {
  removed.delete(key(projectId, fileId));
}
type IdTreeNode = { id: string; title?: string; children?: ReadonlyArray<IdTreeNode> };
const knownTreeTitlesByProject = new Map<string, Map<string, string | undefined>>();
const MAX_KNOWN_TREE_PROJECTS = 16;

function collectTreeEntries(
  nodes: ReadonlyArray<IdTreeNode>,
  target: Map<string, string | undefined>,
): void {
  for (const node of nodes) {
    target.set(node.id, node.title);
    if (node.children?.length) collectTreeEntries(node.children, target);
  }
}

export function recordKnownProjectTree(projectId: string, nodes: ReadonlyArray<IdTreeNode>): void {
  const entries = new Map<string, string | undefined>();
  collectTreeEntries(nodes, entries);
  if (knownTreeTitlesByProject.has(projectId)) {
    knownTreeTitlesByProject.delete(projectId);
  } else if (knownTreeTitlesByProject.size >= MAX_KNOWN_TREE_PROJECTS) {
    const oldestKey = knownTreeTitlesByProject.keys().next().value;
    if (oldestKey !== undefined) knownTreeTitlesByProject.delete(oldestKey);
  }
  knownTreeTitlesByProject.set(projectId, entries);
}

export function isFileInKnownProjectTree(
  projectId: string | null | undefined,
  fileId: string | null | undefined,
): boolean {
  if (!projectId || !fileId) return false;
  return knownTreeTitlesByProject.get(projectId)?.has(fileId) ?? false;
}

export function hasKnownProjectTreeTitleMismatch(
  projectId: string | null | undefined,
  fileId: string | null | undefined,
  reportedTitle: string | null | undefined,
): boolean {
  if (!projectId || !fileId) return false;
  const normalizedReported = reportedTitle?.trim();
  if (!normalizedReported) return false;
  const knownTitle = knownTreeTitlesByProject.get(projectId)?.get(fileId);
  return typeof knownTitle === "string" && knownTitle.trim() !== normalizedReported;
}

export function clearKnownProjectTrees(): void {
  knownTreeTitlesByProject.clear();
}

export function clearLiveTreeRemoved(projectId: string, nodes: ReadonlyArray<IdTreeNode>): void {
  for (const node of nodes) {
    removed.delete(key(projectId, node.id));
    if (node.children?.length) clearLiveTreeRemoved(projectId, node.children);
  }
}
export function notifyFileRemoved(projectId: string, fileId: string): void {
  removed.add(key(projectId, fileId));
  knownTreeTitlesByProject.get(projectId)?.delete(fileId);
  window.dispatchEvent(new CustomEvent<FileRemovedDetail>(FILE_REMOVED_EVENT, { detail: { projectId, fileId } }));
}

// The chat owns the one router leave guard. Editors contribute this additional
// reason to protect a deleted draft whose only remaining copy is in memory.
const unprotectedProjects = new Set<string>();
const protectionListeners = new Set<() => void>();
export function setUnprotectedDeletedDraft(projectId: string, active: boolean): void {
  if (unprotectedProjects.has(projectId) === active) return;
  if (active) unprotectedProjects.add(projectId);
  else unprotectedProjects.delete(projectId);
  protectionListeners.forEach(listener => listener());
}
export const hasAnyUnprotectedDeletedDraft = (): boolean => unprotectedProjects.size > 0;
export function subscribeDeletedDraftProtection(listener: () => void): () => void {
  protectionListeners.add(listener);
  return () => { protectionListeners.delete(listener); };
}
