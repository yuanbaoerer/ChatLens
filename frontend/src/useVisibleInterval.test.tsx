import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest'
import {act,renderHook} from '@testing-library/react'
import {useVisibleInterval} from './useVisibleInterval'

function setVisibility(value:'visible'|'hidden'){
  Object.defineProperty(document,'visibilityState',{configurable:true,value})
  document.dispatchEvent(new Event('visibilitychange'))
}

describe('useVisibleInterval', () => {
  beforeEach(()=>{
    vi.useFakeTimers()
    Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'})
  })
  afterEach(()=>{
    vi.useRealTimers()
  })

  it('polls while visible and pauses while hidden', () => {
    const callback=vi.fn()
    const {unmount}=renderHook(()=>useVisibleInterval(callback,1200))

    act(()=>{vi.advanceTimersByTime(1200)})
    expect(callback).toHaveBeenCalledTimes(1)

    act(()=>setVisibility('hidden'))
    act(()=>{vi.advanceTimersByTime(5000)})
    expect(callback).toHaveBeenCalledTimes(1)

    act(()=>setVisibility('visible'))
    expect(callback).toHaveBeenCalledTimes(2)
    act(()=>{vi.advanceTimersByTime(1200)})
    expect(callback).toHaveBeenCalledTimes(3)

    unmount()
    act(()=>{vi.advanceTimersByTime(5000)})
    expect(callback).toHaveBeenCalledTimes(3)
  })

  it('does not poll while disabled', () => {
    const callback=vi.fn()
    renderHook(()=>useVisibleInterval(callback,1200,false))
    act(()=>{vi.advanceTimersByTime(5000)})
    expect(callback).not.toHaveBeenCalled()
  })
})
