import {beforeEach,describe,expect,it,vi} from 'vitest'
import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import type {ChatlensCacheStats,ChatlensRetentionStatus} from '@/types/chatlens'
import {RetentionSettings} from './RetentionSettings'
const mockCall=vi.fn()

vi.mock('./native',()=>({
  call:(action:string,payload?:unknown)=>mockCall(action,payload),
}))

function deferred<T>(){
  let resolve!:(value:T)=>void
  let reject!:(reason?:unknown)=>void
  const promise=new Promise<T>((res,rej)=>{resolve=res;reject=rej})
  return {promise,resolve,reject}
}

function makeRetentionStatus(overrides:Partial<ChatlensRetentionStatus>={}):ChatlensRetentionStatus{
  return {
    policy:{max_age_days:90,max_runs:50},
    schedule_hours:24,
    last_purge_at:'2026-12-10T08:00:00Z',
    next_purge_at:'2026-12-11T08:00:00Z',
    runs:5,
    active_runs:1,
    ...overrides,
  }
}

function makeCacheStats(overrides:Partial<ChatlensCacheStats>={}):ChatlensCacheStats{
  return {
    entries:4,
    hits:12,
    total_bytes:2048,
    ...overrides,
  }
}

describe('RetentionSettings',()=>{
  beforeEach(()=>{
    mockCall.mockReset()
  })

  it('validates retention inputs client-side before saving', async ()=>{
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_retention_status')return makeRetentionStatus()
      if(action==='chatlens_cache_stats')return makeCacheStats()
      return {}
    })
    render(<RetentionSettings/>)

    await screen.findByText(/当前 5 次运行/)
    const inputs=screen.getAllByRole('spinbutton') as HTMLInputElement[]
    fireEvent.change(inputs[0],{target:{value:'0'}})
    fireEvent.click(screen.getByRole('button',{name:'保存策略'}))

    const ageAlert=screen.getByRole('alert')
    expect(ageAlert.textContent).toContain('保留天数必须是正整数')
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_retention_set',expect.anything())

    const checkboxes=screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[0])
    fireEvent.click(checkboxes[1])
    fireEvent.click(screen.getByRole('button',{name:'保存策略'}))

    expect(screen.getByRole('alert').textContent).toContain('启用定时清理前请至少设置一个保留条件')
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_retention_set',expect.anything())
  })

  it('disables policy and schedule controls while saving', async ()=>{
    const saveDeferred=deferred<ChatlensRetentionStatus>()
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_retention_status')return makeRetentionStatus()
      if(action==='chatlens_cache_stats')return makeCacheStats()
      if(action==='chatlens_retention_set')return saveDeferred.promise
      return {}
    })

    render(<RetentionSettings/>)
    await screen.findByText(/当前 5 次运行/)

    const saveButton=screen.getByRole('button',{name:'保存策略'}) as HTMLButtonElement
    const checkboxes=screen.getAllByRole('checkbox') as HTMLButtonElement[]
    const inputs=screen.getAllByRole('spinbutton') as HTMLInputElement[]

    fireEvent.click(saveButton)

    expect(saveButton.disabled).toBe(true)
    for(const box of checkboxes)expect(box.disabled).toBe(true)
    for(const input of inputs)expect(input.disabled).toBe(true)

    saveDeferred.resolve(makeRetentionStatus())
    await waitFor(()=>{
      expect(saveButton.disabled).toBe(false)
      expect(inputs[0].disabled).toBe(false)
    })
  })

  it('uses two-step manual purge and renders deleted_run_ids.length summary', async ()=>{
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_retention_status')return makeRetentionStatus()
      if(action==='chatlens_cache_stats')return makeCacheStats()
      if(action==='chatlens_retention_purge'){
        return {
          status:makeRetentionStatus({runs:3}),
          result:{
            deleted:2,
            deleted_run_ids:['run_1','run_2'],
            kept:3,
            skipped_active:1,
            skipped_invalid:0,
            failed:0,
          },
        }
      }
      return {}
    })

    render(<RetentionSettings/>)
    const purgeButton=await screen.findByRole('button',{name:'立即清理'})
    fireEvent.click(purgeButton)

    expect(mockCall).not.toHaveBeenCalledWith('chatlens_retention_purge',expect.anything())
    const confirmButton=screen.getByRole('button',{name:'确认清理'})
    fireEvent.click(confirmButton)

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_retention_purge',undefined)
    })
    const status=await screen.findByRole('status')
    expect(status.textContent).toContain('已删除 2 次历史运行')
    expect(status.textContent).toContain('保留 3 次')
    expect(status.textContent).toContain('跳过 1 个进行中')
  })

  it('loads and displays stage cache stats and clears cache via two-step confirmation', async ()=>{
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_retention_status')return makeRetentionStatus()
      if(action==='chatlens_cache_stats')return makeCacheStats({entries:7,hits:19,total_bytes:15360})
      if(action==='chatlens_cache_clear')return {cleared_entries:7,entries:0,hits:0,total_bytes:0}
      return {}
    })

    render(<RetentionSettings/>)
    expect(await screen.findByText(/7 项缓存 · 命中 19 次 · 15\.0 KB/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button',{name:'清空缓存'}))
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_cache_clear',expect.anything())

    fireEvent.click(screen.getByRole('button',{name:'确认清空'}))
    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_cache_clear',undefined)
    })

    expect(await screen.findByText(/0 项缓存 · 命中 0 次 · 0 B/)).toBeTruthy()
    const status=await screen.findByRole('status')
    expect(status.textContent).toContain('已清空 7 项确定性阶段缓存')
  })

  it('ignores unsupported chatlens_cache_stats failures without breaking retention UI', async ()=>{
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_retention_status')return makeRetentionStatus()
      if(action==='chatlens_cache_stats')throw new Error('unsupported')
      return {}
    })

    render(<RetentionSettings/>)
    await screen.findByText(/当前 5 次运行/)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByText('暂无缓存统计')).toBeTruthy()
  })
})
