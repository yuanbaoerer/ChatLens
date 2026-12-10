import {act,renderHook} from '@testing-library/react'
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest'
import type {ChatlensGroupMember} from '@/types/chatlens'
import {useGroupMembers} from './useGroupMembers'

const alice = {
  sender_pseudonym: 'u_alice',
  display_name: 'Alice',
  message_count: 2,
  last_active_at: 100,
} as ChatlensGroupMember

const bob = {
  sender_pseudonym: 'u_bob',
  display_name: 'Bob',
  message_count: 1,
  last_active_at: 101,
} as ChatlensGroupMember

const baseProps = {
  libraryRoot: 'archive-root',
  accountKey: 'wxid',
  demo: false,
  group: 'g1',
  startIso: '2026-01-01T00:00:00',
  endIso: '2026-01-02T00:00:00',
  debounceMs: 120,
}

describe('useGroupMembers', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('clears stale members immediately when the group changes', async () => {
    const call = vi.fn()
      .mockResolvedValueOnce({members: [alice]})
      .mockResolvedValueOnce({members: [bob]})
    const {result, rerender} = renderHook(
      (props: typeof baseProps & {call: typeof call}) => useGroupMembers(props),
      {initialProps: {...baseProps, call}},
    )

    expect(result.current.busy).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(120) })
    expect(call).toHaveBeenCalledTimes(1)
    expect(result.current.members).toEqual([alice])

    rerender({...baseProps, group: 'g2', call})
    expect(result.current.members).toEqual([])
    expect(result.current.busy).toBe(true)

    await act(async () => { await vi.advanceTimersByTimeAsync(120) })
    expect(call).toHaveBeenCalledTimes(2)
    expect(call).toHaveBeenLastCalledWith('chatlens_group_members', {
      group_id: 'g2',
      start: baseProps.startIso,
      end: baseProps.endIso,
    })
    expect(result.current.members).toEqual([bob])
  })

  it('clears the list and busy state without a request when the selection is incomplete', () => {
    const call = vi.fn()
    const {result, rerender} = renderHook(
      (props: typeof baseProps & {call: typeof call}) => useGroupMembers(props),
      {initialProps: {...baseProps, group: '', call}},
    )

    expect(result.current.members).toEqual([])
    expect(result.current.busy).toBe(false)
    expect(call).not.toHaveBeenCalled()

    rerender({...baseProps, group: 'g1', startIso: undefined, call})
    expect(result.current.members).toEqual([])
    expect(result.current.busy).toBe(false)
    expect(call).not.toHaveBeenCalled()
  })
})
