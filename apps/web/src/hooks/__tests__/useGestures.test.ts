import { renderHook, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useSwipeGestures, usePinchGesture, usePinchZoom, type SwipeGestureEvent, type PinchGestureEvent } from '../useGestures'

type Point = { clientX: number; clientY: number }

function createMockTouchList(touches: Point[]): React.TouchList {
  const arr = touches.map((t, index) => ({
    clientX: t.clientX, clientY: t.clientY, screenX: t.clientX, screenY: t.clientY,
    pageX: t.clientX, pageY: t.clientY, identifier: index, target: null as unknown as EventTarget,
  }))
  return { length: arr.length, item: (i: number) => arr[i] || null, ...arr } as unknown as React.TouchList
}

function createMockTouchEvent(touches: Point[], changedTouches?: Point[]): React.TouchEvent {
  const t = createMockTouchList(touches)
  const c = changedTouches ? createMockTouchList(changedTouches) : t
  return {
    nativeEvent: { touches: t as unknown as TouchList, changedTouches: c as unknown as TouchList } as TouchEvent,
    touches: t, changedTouches: c, preventDefault: vi.fn(), stopPropagation: vi.fn(), persist: vi.fn(),
  } as unknown as React.TouchEvent
}

async function performSwipe(
  handlers: ReturnType<ReturnType<typeof useSwipeGestures>['bind']>,
  start: Point | null,
  end: Point,
  ms = 100,
) {
  if (start) handlers.onTouchStart(createMockTouchEvent([start]))
  const endEvent = createMockTouchEvent([], [end])
  await act(async () => {
    if (ms > 0) vi.advanceTimersByTime(ms)
    handlers.onTouchEnd(endEvent)
  })
  return endEvent
}

async function performPinch(
  handlers: { onTouchStart: (e: React.TouchEvent) => void; onTouchMove: (e: React.TouchEvent) => void; onTouchEnd: (e: React.TouchEvent) => void },
  startPts: Point[] | null,
  movePts: Point[],
) {
  if (startPts) {
    await act(async () => { handlers.onTouchStart(createMockTouchEvent(startPts)) })
  }
  await act(async () => { handlers.onTouchMove(createMockTouchEvent(movePts)) })
}

describe('useGestures', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

  describe('useSwipeGestures', () => {
    it.each([
      { dir: 'right', start: { clientX: 100, clientY: 200 }, end: { clientX: 200, clientY: 200 }, opts: undefined, deltaKey: 'deltaX' as const, delta: 100 },
      { dir: 'left', start: { clientX: 200, clientY: 200 }, end: { clientX: 100, clientY: 200 }, opts: undefined, deltaKey: 'deltaX' as const, delta: -100 },
      { dir: 'up', start: { clientX: 100, clientY: 200 }, end: { clientX: 100, clientY: 100 }, opts: { enableVerticalSwipe: true }, deltaKey: 'deltaY' as const, delta: -100 },
      { dir: 'down', start: { clientX: 100, clientY: 100 }, end: { clientX: 100, clientY: 200 }, opts: { enableVerticalSwipe: true }, deltaKey: 'deltaY' as const, delta: 100 },
    ])('detects swipe $dir with velocity', async ({ dir, start, end, opts, deltaKey, delta }) => {
      const onSwipe = vi.fn()
      const { result } = renderHook(() => useSwipeGestures(onSwipe, opts))
      const handlers = result.current.bind()
      expect(typeof handlers.onTouchStart).toBe('function')
      expect(typeof handlers.onTouchEnd).toBe('function')

      await performSwipe(handlers, start, end, 100)
      expect(onSwipe).toHaveBeenCalledOnce()
      const evt = onSwipe.mock.calls[0][0] as SwipeGestureEvent
      expect(evt.direction).toBe(dir)
      expect(evt[deltaKey]).toBe(delta)
      expect(evt.velocity).toBeCloseTo(1, 1)
    })

    it.each([
      { label: 'below threshold', start: { clientX: 100, clientY: 200 }, end: { clientX: 150, clientY: 200 }, ms: 100, opts: { swipeThreshold: 100 } },
      { label: 'exceeds timeout', start: { clientX: 100, clientY: 200 }, end: { clientX: 200, clientY: 200 }, ms: 500, opts: { swipeTimeout: 200 } },
      { label: 'below velocity', start: { clientX: 100, clientY: 200 }, end: { clientX: 200, clientY: 200 }, ms: 500, opts: { swipeVelocity: 1 } },
      { label: 'vertical disabled by default', start: { clientX: 100, clientY: 100 }, end: { clientX: 100, clientY: 200 }, ms: 100, opts: undefined },
      { label: 'missing touchstart', start: null, end: { clientX: 200, clientY: 200 }, ms: 0, opts: undefined },
    ])('does not trigger when $label', async ({ start, end, ms, opts }) => {
      const onSwipe = vi.fn()
      const { result } = renderHook(() => useSwipeGestures(onSwipe, opts))
      await performSwipe(result.current.bind(), start, end, ms)
      expect(onSwipe).not.toHaveBeenCalled()
    })

    it('honors custom swipeThreshold, swipeTimeout, and preventDefaultTouch', async () => {
      const onSwipe = vi.fn()
      const r1 = renderHook(() => useSwipeGestures(onSwipe, { swipeThreshold: 30 }))
      await performSwipe(r1.result.current.bind(), { clientX: 100, clientY: 200 }, { clientX: 150, clientY: 200 }, 100)
      expect(onSwipe).toHaveBeenCalledTimes(1)

      const r2 = renderHook(() => useSwipeGestures(onSwipe, { swipeTimeout: 500 }))
      await performSwipe(r2.result.current.bind(), { clientX: 100, clientY: 200 }, { clientX: 300, clientY: 200 }, 300)
      expect(onSwipe).toHaveBeenCalledTimes(2)

      const r3 = renderHook(() => useSwipeGestures(onSwipe, { preventDefaultTouch: true }))
      const endEvt = await performSwipe(r3.result.current.bind(), { clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }, 100)
      expect(endEvt.preventDefault).toHaveBeenCalled()
    })
  })

  describe('usePinchGesture', () => {
    it.each([
      { label: 'pinch out (2x)', start: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], move: [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }], scale: 2, center: { x: 150, y: 200 } },
      { label: 'pinch in (0.5x)', start: [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }], move: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], scale: 0.5, center: { x: 150, y: 200 } },
      { label: 'center point tracking', start: [{ clientX: 100, clientY: 200 }, { clientX: 300, clientY: 200 }], move: [{ clientX: 50, clientY: 200 }, { clientX: 350, clientY: 200 }], scale: 1.5, center: { x: 200, y: 200 } },
    ])('detects $label', async ({ start, move, scale, center }) => {
      const onPinch = vi.fn()
      const { result } = renderHook(() => usePinchGesture(onPinch))
      const handlers = result.current.bind()
      await performPinch(handlers, start, move)
      expect(onPinch).toHaveBeenCalledOnce()
      const evt = onPinch.mock.calls[0][0] as PinchGestureEvent
      expect(evt.scale).toBeCloseTo(scale, 0)
      expect(evt.center).toEqual(center)
    })

    it('enforces pinchThreshold, resets on touchend, and ignores single-touch or missing start', async () => {
      const onPinch = vi.fn()
      const { result } = renderHook(() => usePinchGesture(onPinch, { pinchThreshold: 0.5 }))
      const handlers = result.current.bind()

      // Below threshold (1.1x) -> ignored; above threshold (2x) -> fired.
      await performPinch(handlers, [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], [{ clientX: 95, clientY: 200 }, { clientX: 205, clientY: 200 }])
      expect(onPinch).not.toHaveBeenCalled()
      await performPinch(handlers, null, [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }])
      expect(onPinch).toHaveBeenCalledTimes(1)

      // Touch end resets; new pinch starts fresh.
      await act(async () => { handlers.onTouchEnd(createMockTouchEvent([])) })
      await performPinch(handlers, null, [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }])
      expect(onPinch).toHaveBeenCalledTimes(1)

      // Single touch ignored.
      await performPinch(handlers, [{ clientX: 100, clientY: 200 }], [{ clientX: 150, clientY: 200 }])
      expect(onPinch).toHaveBeenCalledTimes(1)

      // Fresh two-finger pinch works after reset.
      await performPinch(handlers, [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }])
      expect(onPinch).toHaveBeenCalledTimes(2)
    })
  })

  describe('usePinchZoom', () => {
    it('supports initial zoom, setZoom, and resetZoom to initial value', () => {
      const def = renderHook(() => usePinchZoom())
      expect(def.result.current.zoom).toBe(1)
      act(() => def.result.current.setZoom(1.8))
      expect(def.result.current.zoom).toBe(1.8)
      act(() => def.result.current.resetZoom())
      expect(def.result.current.zoom).toBe(1)

      const custom = renderHook(() => usePinchZoom(1.5))
      expect(custom.result.current.zoom).toBe(1.5)
      act(() => custom.result.current.setZoom(2))
      act(() => custom.result.current.resetZoom())
      expect(custom.result.current.zoom).toBe(1.5)
    })

    it.each([
      { label: 'pinch out', start: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], move: [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }], expected: 2 },
      { label: 'pinch in', start: [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }], move: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], expected: 0.5 },
      { label: 'min zoom clamp', start: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], move: [{ clientX: 125, clientY: 200 }, { clientX: 175, clientY: 200 }], expected: 0.5 },
      { label: 'max zoom clamp', start: [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], move: [{ clientX: 0, clientY: 200 }, { clientX: 300, clientY: 200 }], expected: 2 },
    ])('handles $label with bounds [0.5, 2]', async ({ start, move, expected }) => {
      const { result } = renderHook(() => usePinchZoom(1, 0.5, 2))
      await performPinch(result.current.bind(), start, move)
      expect(result.current.zoom).toBeCloseTo(expected, 1)
    })

    it('accumulates zoom across multiple pinch gestures up to max', async () => {
      const { result } = renderHook(() => usePinchZoom())
      const handlers = result.current.bind()
      await performPinch(handlers, [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }])
      const zoomAfterFirst = result.current.zoom
      await act(async () => { handlers.onTouchEnd(createMockTouchEvent([])) })
      await performPinch(handlers, [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], [{ clientX: 50, clientY: 200 }, { clientX: 250, clientY: 200 }])
      expect(result.current.zoom).toBe(Math.min(2, zoomAfterFirst * 2))
    })
  })
})
