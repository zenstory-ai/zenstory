import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { StreamRenderItem } from '../../../hooks/streaming/types';
import type { ToolCall } from '../../../types';
import { recoveredEditCallIds } from '../editRecovery';
import { OrderedMessageItems } from '../OrderedMessageItems';

vi.mock('../../LazyMarkdown', () => ({
  LazyMarkdown: ({ children }: { children: string }) => <div>{children}</div>,
}));

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: vi.fn() },
  useTranslation: () => ({ t: (key: string) => key }),
}));

const notFound = (id: string, fileId: string): ToolCall => ({
  id,
  tool_name: 'edit_file',
  arguments: { id: fileId },
  status: 'error',
  error: 'not found',
  result: { status: 'error', error_type: 'anchor_not_found', mutation_applied: false, data: { id: fileId, title: '第1章' } },
});

const partial = (id: string, fileId: string): ToolCall => ({
  id,
  tool_name: 'edit_file',
  arguments: { id: fileId },
  status: 'success',
  result: {
    status: 'partial',
    mutation_applied: true,
    data: {
      id: fileId,
      title: '第1章',
      edits_applied: 1,
      partial_success: true,
      failed_edits: [{ index: 1, error_type: 'anchor_not_found' }],
    },
  },
});

const success = (id: string, fileId: string): ToolCall => ({
  id,
  tool_name: 'edit_file',
  arguments: { id: fileId },
  status: 'success',
  result: { status: 'success', mutation_applied: true, data: { id: fileId, title: '第1章', edits_applied: 1 } },
});

describe('recoveredEditCallIds', () => {
  it('marks a failed edit repaired by a later successful edit on the same file', () => {
    expect([...recoveredEditCallIds([notFound('a', 'f1'), success('b', 'f1')])]).toEqual(['a']);
  });

  it.each(['old_not_in_paragraph', 'paragraph_out_of_range', 'paragraph_not_read'])(
    'marks a %s paragraph-targeting failure repaired by a later successful edit on the same file',
    (errorType) => {
      const failed: ToolCall = {
        ...notFound('a', 'f1'),
        arguments: { id: 'f1', edits: [{ op: 'replace', paragraph: 12, old: '雨', new: '风' }] },
        result: { status: 'error', error_type: errorType, mutation_applied: false, data: { id: 'f1' } },
      };
      expect([...recoveredEditCallIds([failed, success('b', 'f1')])]).toEqual(['a']);
      expect([...recoveredEditCallIds([failed, success('b', 'f2')])]).toEqual([]);
    },
  );

  it('marks a partial edit repaired by a later successful edit on the same file', () => {
    expect([...recoveredEditCallIds([partial('a', 'f1'), success('b', 'f1')])]).toEqual(['a']);
  });

  it('keeps failures without a later success on the same file', () => {
    expect(recoveredEditCallIds([notFound('a', 'f1')]).size).toBe(0);
    expect(recoveredEditCallIds([notFound('a', 'f1'), success('b', 'f2')]).size).toBe(0);
    expect(recoveredEditCallIds([success('b', 'f1'), notFound('a', 'f1')]).size).toBe(0);
  });

  it('does not treat a later partial or no-change edit as a repair', () => {
    expect(recoveredEditCallIds([notFound('a', 'f1'), partial('b', 'f1')]).has('a')).toBe(false);
    const noChange: ToolCall = {
      ...success('b', 'f1'),
      result: { status: 'success', mutation_applied: false, data: { id: 'f1', edits_applied: 0 } },
    };
    expect(recoveredEditCallIds([notFound('a', 'f1'), noChange]).size).toBe(0);
  });

  it('keeps failures that a re-quote cannot repair (author changed the file)', () => {
    const stale: ToolCall = {
      ...notFound('a', 'f1'),
      result: { status: 'error', error_type: 'stale_content', data: { id: 'f1' } },
    };
    expect(recoveredEditCallIds([stale, success('b', 'f1')]).size).toBe(0);
  });

  it('reads the target file id from the arguments when the error result carries none', () => {
    const bare: ToolCall = { ...notFound('a', 'f1'), result: { status: 'error', error_type: 'anchor_not_found' } };
    expect([...recoveredEditCallIds([bare, success('b', 'f1')])]).toEqual(['a']);
  });

  it('accepts a later committed batch_replace_files that covers the file, not a dry run', () => {
    const batch = (dryRun: boolean): ToolCall => ({
      id: 'b',
      tool_name: 'batch_replace_files',
      arguments: {},
      status: 'success',
      result: { status: 'success', mutation_applied: true, data: { dry_run: dryRun, files: [{ id: 'f1' }] } },
    });
    expect([...recoveredEditCallIds([notFound('a', 'f1'), batch(false)])]).toEqual(['a']);
    expect(recoveredEditCallIds([notFound('a', 'f1'), batch(true)]).size).toBe(0);
  });
});

describe('OrderedMessageItems edit recovery', () => {
  const timestamp = new Date();

  it('collapses a failed edit repaired later in the round into one expandable muted line', () => {
    const items: StreamRenderItem[] = [
      { id: 't1', type: 'tool_calls', toolCalls: [notFound('a', 'f1')], timestamp },
      { id: 'c1', type: 'content', content: '我重新定位一下。', timestamp },
      { id: 't2', type: 'tool_calls', toolCalls: [success('b', 'f1')], timestamp },
    ];
    render(<OrderedMessageItems items={items} />);

    const toggle = screen.getByRole('button', { name: /tool\.editRecovered/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('chat:tool.failureHint.notFound')).not.toBeInTheDocument();
    expect(screen.getAllByText('chat:tool.edit_success')).toHaveLength(1);

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('chat:tool.failureHint.notFound')).toBeInTheDocument();
  });

  it('keeps the failure card when no later edit on that file succeeded', () => {
    const items: StreamRenderItem[] = [
      { id: 't1', type: 'tool_calls', toolCalls: [notFound('a', 'f1'), success('b', 'f2')], timestamp },
    ];
    render(<OrderedMessageItems items={items} />);

    expect(screen.queryByRole('button', { name: /tool\.editRecovered/ })).not.toBeInTheDocument();
    expect(screen.getByText('chat:tool.failureHint.notFound')).toBeInTheDocument();
  });
});
