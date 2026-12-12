import {beforeEach,describe,expect,it,vi} from 'vitest'
import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import type {ChatlensRetentionStatus} from '@/types/chatlens'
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

describe('RetentionSettings',()=>{
  beforeEach(()=>{
    mockCall.mockReset()
  })

  it('validates retention inputs client-side before saving', async ()=>{
    mockCall.mockResolvedValueOnce(makeRetentionStatus())
    render(<RetentionSettings/>)

    await screen.findByText(/当前 5 次运行/)
    const inputs=screen.getAllByRole('spinbutton') as HTMLInputElement[]
    fireEvent.change(inputs[0],{target:{value:'0'}})
    fireEvent.click(screen.getByRole('button',{name:'保存策略'}))

    const ageAlert=screen.getByRole('alert')
    expect(ageAlert.textContent).toContain('保留天数必须是正整数')
    expect(mockCall).toHaveBeenCalledTimes(1)

    const checkboxes=screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[0])
    fireEvent.click(checkboxes[1])
    fireEvent.click(screen.getByRole('button',{name:'保存策略'}))

    expect(screen.getByRole('alert').textContent).toContain('启用定时清理前请至少设置一个保留条件')
    expect(mockCall).toHaveBeenCalledTimes(1)
  })

  it('disables policy and schedule controls while saving', async ()=>{
    const saveDeferred=deferred<ChatlensRetentionStatus>()
    mockCall
      .mockResolvedValueOnce(makeRetentionStatus())
      .mockReturnValueOnce(saveDeferred.promise)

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
    mockCall
      .mockResolvedValueOnce(makeRetentionStatus())
      .mockResolvedValueOnce({
        status:makeRetentionStatus({runs:3}),
        result:{
          deleted:2,
          deleted_run_ids:['run_1','run_2'],
          kept:3,
          skipped_active:1,
          skipped_invalid:0,
          failed:0,
        },
      })

    render(<RetentionSettings/>)
    const purgeButton=await screen.findByRole('button',{name:'立即清理'})
    fireEvent.click(purgeButton)

    expect(mockCall).toHaveBeenCalledTimes(1)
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
})
