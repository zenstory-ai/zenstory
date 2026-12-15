/**
 * Which failed or partial edit cards in one round were repaired by a later edit.
 *
 * Purely structural: compares target file ids and call order within the same
 * assistant round. A failed (text not found / not in the named paragraph / paragraph
 * out of range / ambiguous / invalid) or partial
 * `edit_file` call counts as recovered only when a LATER `edit_file` on the same
 * file id succeeded cleanly with `mutation_applied=true`, or a later
 * `batch_replace_files` committed a change to that file. Without such a later
 * success the failure card stays as is.
 *
 * @module components/chat/editRecovery
 */

import type { ToolCall } from '../../types';
import { classifyToolFailure, type ToolFailureKind } from './toolCards/toolCardHelpers';

const EDIT_TOOL_NAME = 'edit_file';
const BATCH_REPLACE_TOOL_NAME = 'batch_replace_files';

/** Failures a re-quoted edit can repair (not author-protection / stale / guard refusals). */
const RECOVERABLE_FAILURE_KINDS: ReadonlySet<ToolFailureKind> = new Set([
  'notFound',
  'notInParagraph',
  'paragraphOutOfRange',
  'paragraphNotRead',
  'ambiguous',
  'invalidEdit',
]);

type Payload = Record<string, unknown>;

const asObject = (value: unknown): Payload | undefined =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Payload) : undefined;

const readId = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value.trim() : null;

const objectList = (value: unknown): Payload[] =>
  Array.isArray(value) ? value.map(asObject).filter((item): item is Payload => Boolean(item)) : [];

const editTargetFileId = (call: ToolCall): string | null => {
  const result = asObject(call.result);
  const data = asObject(result?.data);
  const args = asObject(call.arguments);
  return (
    readId(data?.id)
    ?? readId(result?.id)
    ?? readId(data?.file_id)
    ?? readId(result?.file_id)
    ?? readId(args?.id)
    ?? readId(args?.file_id)
    ?? readId(args?.fileId)
  );
};

const failedEditsOf = (call: ToolCall): Payload[] => {
  const result = asObject(call.result);
  const data = asObject(result?.data);
  const fromData = objectList(data?.failed_edits);
  return fromData.length > 0 ? fromData : objectList(result?.failed_edits);
};

const isPartialEdit = (call: ToolCall): boolean => {
  const result = asObject(call.result);
  const data = asObject(result?.data);
  return failedEditsOf(call).length > 0 || data?.partial_success === true || result?.partial_success === true;
};

const errorTypeOf = (call: ToolCall): string | undefined => {
  const result = asObject(call.result);
  const data = asObject(result?.data);
  const top = readId(result?.error_type) ?? readId(data?.error_type);
  if (top) return top;
  return readId(failedEditsOf(call)[0]?.error_type) ?? undefined;
};

/** A failed or partial edit_file card that a later success on the same file can supersede. */
const isRecoverableEditFailure = (call: ToolCall): boolean => {
  if (call.tool_name !== EDIT_TOOL_NAME) return false;
  if (call.status === 'error') {
    return RECOVERABLE_FAILURE_KINDS.has(classifyToolFailure(errorTypeOf(call)));
  }
  return call.status === 'success' && isPartialEdit(call);
};

const mutationApplied = (call: ToolCall): boolean => {
  const result = asObject(call.result);
  const data = asObject(result?.data);
  return result?.mutation_applied === true || data?.mutation_applied === true;
};

/** File ids a call changed cleanly (all requested edits applied and saved). */
const cleanlyEditedFileIds = (call: ToolCall): string[] => {
  if (call.status !== 'success' || !mutationApplied(call)) return [];
  if (call.tool_name === EDIT_TOOL_NAME) {
    if (isPartialEdit(call)) return [];
    const fileId = editTargetFileId(call);
    return fileId ? [fileId] : [];
  }
  if (call.tool_name === BATCH_REPLACE_TOOL_NAME) {
    const result = asObject(call.result);
    const data = asObject(result?.data) ?? result;
    if (data?.dry_run === true) return [];
    const files = objectList(data?.files);
    return files.map((file) => readId(file.id)).filter((id): id is string => Boolean(id));
  }
  return [];
};

/**
 * Ids of failed / partial edit calls that a later call in the same round repaired.
 * `calls` must be in execution order.
 */
export const recoveredEditCallIds = (calls: readonly ToolCall[]): ReadonlySet<string> => {
  const recovered = new Set<string>();
  const laterSuccessFileIds = new Set<string>();
  for (let index = calls.length - 1; index >= 0; index -= 1) {
    const call = calls[index];
    if (call.id && isRecoverableEditFailure(call)) {
      const fileId = editTargetFileId(call);
      if (fileId && laterSuccessFileIds.has(fileId)) recovered.add(call.id);
    }
    for (const fileId of cleanlyEditedFileIds(call)) laterSuccessFileIds.add(fileId);
  }
  return recovered;
};
