import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest'
import {act,fireEvent,render,screen,within} from '@testing-library/react'
import type {
  ChatlensEvidenceRecord,
  ChatlensGroup,
  ChatlensGroupMember,
  ChatlensPreview,
  ChatlensReport,
  ChatlensRun,
} from '@/types/chatlens'
import {AnalyticsPage} from './AnalyticsPage'

const mockCall=vi.fn()

vi.mock('./native',()=>({
  call:(action:string,payload?:unknown)=>mockCall(action,payload),
}))

const library={root:'archive-root',wxid:'wxid_test',demo:false}

const sampleGroups:ChatlensGroup[]=[
  {
    source_id:'src_1',
    account_scope:'wxid_test',
    group_id:'g_alpha',
    display_name:'测试群 Alpha',
    message_count_hint:120,
    last_active_at:1765400000,
  },
  {
    source_id:'src_1',
    account_scope:'wxid_test',
    group_id:'g_beta',
    display_name:'历史群 Beta',
    message_count_hint:80,
    last_active_at:1765300000,
  },
]

const sampleMembersAlpha:ChatlensGroupMember[]=[
  {sender_pseudonym:'u_0001',display_name:'Alice',message_count:42,last_active_at:1765400000},
  {sender_pseudonym:'u_0002',display_name:'Bob',message_count:19,last_active_at:1765390000},
]

function makePreview(groupId='g_alpha'):ChatlensPreview{
  return {
    preview_id:'prev_1',
    group:sampleGroups.find(g=>g.group_id===groupId)||sampleGroups[0],
    time_range:{start:'2026-11-12T00:00:00.000Z',end:'2026-12-11T00:00:00.000Z'},
    snapshot_id:'snap_1',
    coverage:{
      status:'good',
      total_top_level:100,
      forward_child_count:5,
      timezone:'Asia/Shanghai',
      earliest_at:'2026-11-12T01:00:00.000Z',
      latest_at:'2026-12-11T01:00:00.000Z',
      by_kind:{text:80,media:20},
      media_by_kind:{},
      media_totals:{eligible:20,readable:20,missing:0,unsupported:0,failed:0,not_requested:0},
      media_coverage_ratio:1,
      flags:[],
      snapshot_diagnostics:[],
    },
    consent:{
      required:true,
      destination:'local_device',
      network_required:false,
      data_categories:['message_text','sender_pseudonyms'],
      providers:[],
      requested_ai_stages:[],
      available_ai_stages:[],
      estimated_calls:0,
      estimated_input_tokens:0,
      warnings:[],
    },
    created_at:'2026-12-11T01:00:00.000Z',
    expires_at:'2026-12-11T01:05:00.000Z',
  }
}

function makeRun(runId:string,status:ChatlensRun['status'],overrides:Partial<ChatlensRun>={}):ChatlensRun{
  return {
    run_id:runId,
    snapshot_id:'snap_1',
    group_id:'g_alpha',
    status,
    progress:status==='succeeded'?1:0.4,
    current_stage:status==='succeeded'?null:'dedup',
    can_cancel:status==='queued'||status==='running',
    stages:[
      {
        index:0,
        analyzer_id:'media_duplicates',
        version:'1.0',
        status:status==='succeeded'?'succeeded':'running',
        progress:status==='succeeded'?1:0.5,
        progress_message:null,
        error_type:null,
        diagnostics:[],
      },
    ],
    coverage:{},
    diagnostics:[],
    created_at:'2026-12-11T01:00:00.000Z',
    started_at:'2026-12-11T01:00:01.000Z',
    finished_at:status==='succeeded'?'2026-12-11T01:00:05.000Z':null,
    ...overrides,
  }
}

function makeReport(runId:string,overrides:Partial<ChatlensReport>={}):ChatlensReport{
  return {
    report_version:'1',
    run_id:runId,
    snapshot_id:'snap_1',
    group_id:'g_alpha',
    group_name:'测试群 Alpha',
    time_range:{start:'2026-11-12T00:00:00.000Z',end:'2026-12-11T00:00:00.000Z'},
    timezone:'Asia/Shanghai',
    generated_at:'2026-12-11T01:00:05.000Z',
    run_status:'succeeded',
    coverage:makePreview().coverage,
    repetition:{
      overall:{
        eligible_messages:100,
        analyzed_messages:100,
        coverage_ratio:1,
        confirmed_duplicate_messages:15,
        duplicate_rate:0.15,
        denominator_note:'top_level',
      },
      by_type:{
        text:{
          kind:'text',
          eligible:80,
          analyzed:80,
          unresolved:0,
          coverage_ratio:1,
          confirmed_duplicate_occurrences:12,
          duplicate_rate:0.15,
          clusters:3,
        },
      },
      separate_counts:{},
    },
    memes:[],
    media_near_candidates:[],
    duplicate_clusters:{
      text:[
        {
          cluster_id:'cl_1',
          relation:'exact_text',
          occurrence_count:4,
          unique_sender_count:2,
          representative_evidence_id:'ev_1',
        },
      ],
    },
    semantic_updates:[],
    semantic_conflicts:[],
    uncertain_items:{},
    activity:{
      activity:{
        active_days:12,
        busiest_date:{date:'2026-12-10',count:28},
        busiest_hour:{hour:21,count:14},
        busiest_weekday:{weekday:4,count:30},
        top_level_messages:100,
        messages_analyzed:100,
        media_messages:20,
        link_messages:3,
        reply_messages:9,
        forward_messages:2,
        forward_child_messages:5,
        first_message_at:'2026-11-12T01:00:00.000Z',
        last_message_at:'2026-12-11T01:00:00.000Z',
        timezone:'Asia/Shanghai',
        top_senders:[{sender:'u_0001',count:42}],
      },
      coverage:{status:'good'},
    },
    topics:null,
    narrative:null,
    sections:{
      objective_roast:{name:'objective_roast',status:'disabled',reason:null,error_type:null,diagnostics:[]},
    },
    diagnostics:[],
    limitations:[],
    selected_quotes:[],
    repeaters:[
      {
        rank:1,
        sender_pseudonym:'u_0001',
        repeat_count:8,
        total_messages:42,
        by_kind:{media:2,forward:0,link:1,text:5,semantic:0},
        short_phrase_repeats:1,
        sample_evidence_ids:['ev_1'],
      },
    ],
    banter:null,
    member_focus:null,
    ...overrides,
  }
}

async function flushMicrotasks(){
  await act(async()=>{
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  })
}

function deferred<T>(){
  let resolve!:(value:T)=>void
  let reject!:(reason?:unknown)=>void
  const promise=new Promise<T>((res,rej)=>{resolve=res;reject=rej})
  return {promise,resolve,reject}
}

function clickRecentRun(groupTitle:string){
  const recentSection=screen.getByText('最近分析').closest('section') as HTMLElement
  const button=within(recentSection).getAllByRole('button').find(el=>
    el.textContent?.includes(groupTitle)&&!el.getAttribute('aria-label')?.startsWith('删除分析'),
  )
  if(!button)throw new Error(`Recent run button not found for ${groupTitle}`)
  fireEvent.click(button)
}

describe('AnalyticsPage',()=>{
  beforeEach(()=>{
    mockCall.mockReset()
    vi.useFakeTimers()
    Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'})
  })

  afterEach(()=>{
    vi.useRealTimers()
  })

  it('runs preview -> consent gate -> start -> status poll -> report render with nested activity', async ()=>{
    let statusCalls=0
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[],generation:{ready:false},decision:{ready:false}}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_preview')return makePreview()
      if(action==='chatlens_start')return {run_id:'run_1'}
      if(action==='chatlens_status'){
        statusCalls+=1
        return statusCalls===1?makeRun('run_1','running'):makeRun('run_1','succeeded')
      }
      if(action==='chatlens_report')return makeReport('run_1')
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    await act(async()=>{await vi.advanceTimersByTimeAsync(150)})
    fireEvent.click(screen.getByRole('button',{name:'预览覆盖范围'}))
    await flushMicrotasks()

    const startBtn=screen.getByRole('button',{name:'开始分析'}) as HTMLButtonElement
    expect(startBtn.disabled).toBe(true)

    fireEvent.click(screen.getByRole('checkbox',{name:/我已确认覆盖范围/}))
    expect(startBtn.disabled).toBe(false)

    fireEvent.click(startBtn)
    await flushMicrotasks()
    expect(screen.getAllByText('分析中').length).toBeGreaterThanOrEqual(1)

    await act(async()=>{await vi.advanceTimersByTimeAsync(1200)})
    await flushMicrotasks()

    expect(screen.getByText('重复与分母')).toBeTruthy()
    expect(screen.getByText('活跃度')).toBeTruthy()
    expect(screen.getByText('2026-12-10 · 28')).toBeTruthy()
  })

  it('stops polling after 5 consecutive errors and recovers via 重试轮询', async ()=>{
    let statusAttempts=0
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_preview')return makePreview()
      if(action==='chatlens_start')return {run_id:'run_poll'}
      if(action==='chatlens_status'){
        statusAttempts+=1
        if(statusAttempts===1)return makeRun('run_poll','running')
        if(statusAttempts<=6)throw new Error('轮询超时')
        return makeRun('run_poll','succeeded')
      }
      if(action==='chatlens_report')return makeReport('run_poll')
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    fireEvent.click(screen.getByRole('button',{name:'预览覆盖范围'}))
    await flushMicrotasks()
    fireEvent.click(screen.getByRole('checkbox',{name:/我已确认覆盖范围/}))
    fireEvent.click(screen.getByRole('button',{name:'开始分析'}))
    await flushMicrotasks()

    for(let i=0;i<5;i++){
      await act(async()=>{await vi.advanceTimersByTimeAsync(1200)})
      await flushMicrotasks()
    }

    expect(statusAttempts).toBe(6)
    const retryPollBtn=screen.getByRole('button',{name:'重试轮询'})
    expect(retryPollBtn).toBeTruthy()

    // No further polling while stopped
    await act(async()=>{await vi.advanceTimersByTimeAsync(3600)})
    expect(statusAttempts).toBe(6)

    fireEvent.click(retryPollBtn)
    await flushMicrotasks()

    expect(statusAttempts).toBe(7)
    expect(screen.getByText('重复与分母')).toBeTruthy()
  })

  it('shows 重新加载报告 on report load failure and recovers on retry', async ()=>{
    let reportAttempts=0
    const terminalRun=makeRun('run_err','succeeded')
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[terminalRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report'){
        reportAttempts+=1
        if(reportAttempts===1)throw new Error('报告文件读取失败')
        return makeReport('run_err')
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    const retryReportBtn=screen.getByRole('button',{name:'重新加载报告'})
    expect(screen.getByText(/报告加载失败：报告文件读取失败/)).toBeTruthy()

    fireEvent.click(retryReportBtn)
    await flushMicrotasks()

    expect(screen.getByText('重复与分母')).toBeTruthy()
  })

  it('keeps polling background active run when viewing a historical run', async ()=>{
    const activeRun=makeRun('run_bg','running',{group_id:'g_alpha'})
    const histRun=makeRun('run_hist','succeeded',{group_id:'g_beta'})
    let bgPolls=0
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[activeRun,histRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_status'){
        bgPolls+=1
        return makeRun('run_bg','running',{progress:0.75})
      }
      if(action==='chatlens_report')return makeReport(payload.run_id,{group_id:'g_beta',group_name:'历史群 Beta'})
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('历史群 Beta')
    await flushMicrotasks()

    expect(screen.getByText(/后台分析进行中：测试群 Alpha/)).toBeTruthy()
    await act(async()=>{await vi.advanceTimersByTimeAsync(1200)})
    await flushMicrotasks()

    expect(bgPolls).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('75%')).toBeTruthy()

    fireEvent.click(screen.getByRole('button',{name:'切回查看'}))
    await flushMicrotasks()
    expect(screen.queryByText(/后台分析进行中：测试群 Alpha/)).toBeNull()
    expect(screen.getByText(/75% · 当前阶段/)).toBeTruthy()
  })

  it('allows two-step per-run deletion only on terminal runs and clears viewed run when deleted', async ()=>{
    const runningRun=makeRun('run_active','running',{group_id:'g_alpha'})
    const doneRun=makeRun('run_done','succeeded',{group_id:'g_beta'})
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[runningRun,doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:[]}
      if(action==='chatlens_status')return runningRun
      if(action==='chatlens_report')return makeReport(payload.run_id,{group_id:'g_beta',group_name:'历史群 Beta'})
      if(action==='chatlens_delete_run')return {run_id:payload.run_id,deleted:true}
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    // Open the terminal run first so report is visible
    clickRecentRun('历史群 Beta')
    await flushMicrotasks()
    expect(screen.getByText('重复与分母')).toBeTruthy()

    const deleteButtons=screen.getAllByRole('button',{name:/删除分析/})
    expect(deleteButtons).toHaveLength(1)
    expect(deleteButtons[0].getAttribute('aria-label')).toContain('历史群 Beta')

    fireEvent.click(deleteButtons[0])
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_delete_run',expect.anything())

    fireEvent.click(screen.getByRole('button',{name:'确认删除'}))
    await flushMicrotasks()

    expect(mockCall).toHaveBeenCalledWith('chatlens_delete_run',{run_id:'run_done'})
    expect(screen.queryByText('重复与分母')).toBeNull()
    expect(screen.queryByRole('button',{name:/历史群 Beta/})).toBeNull()
  })

  it('shows loading, empty, and error states inside evidence dialog', async ()=>{
    const doneRun=makeRun('run_ev','succeeded')
    const firstEvidence=deferred<{records:ChatlensEvidenceRecord[]}>()
    let evCallCount=0

    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report')return makeReport('run_ev')
      if(action==='chatlens_evidence'){
        evCallCount+=1
        if(evCallCount===1)return firstEvidence.promise
        throw new Error('证据索引已损坏')
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    fireEvent.click(screen.getByRole('button',{name:'查看证据'}))
    const dialog=screen.getByRole('dialog')
    expect(within(dialog).getByText('正在加载证据...')).toBeTruthy()

    firstEvidence.resolve({records:[]})
    await flushMicrotasks()
    expect(within(dialog).getByText('未找到对应的本地证据')).toBeTruthy()

    // Close and trigger error
    fireEvent.keyDown(dialog,{key:'Escape'})
    await flushMicrotasks()

    fireEvent.click(screen.getByRole('button',{name:'查看证据'}))
    await flushMicrotasks()

    const errorDialog=screen.getByRole('dialog')
    expect(within(errorDialog).getByRole('alert').textContent).toContain('证据索引已损坏')
  })

  it('bounds duplicate_clusters to 20 items initially with expand/collapse toggle', async ()=>{
    const doneRun=makeRun('run_clusters','succeeded')
    const manyClusters=Array.from({length:25},(_,i)=>({
      cluster_id:`cl_${i+1}`,
      relation:'exact_text',
      occurrence_count:i+2,
      unique_sender_count:2,
    }))

    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report')return makeReport('run_clusters',{duplicate_clusters:{text:manyClusters}})
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    expect(screen.getByText('cl_20')).toBeTruthy()
    expect(screen.queryByText('cl_21')).toBeNull()

    fireEvent.click(screen.getByRole('button',{name:'展开全部 (25)'}))
    expect(screen.getByText('cl_25')).toBeTruthy()

    fireEvent.click(screen.getByRole('button',{name:'收起'}))
    expect(screen.queryByText('cl_21')).toBeNull()
  })

  it('avoids stale member labels for another range/group and supports keyboard MemberPicker', async ()=>{
    const otherRun=makeRun('run_other','succeeded',{group_id:'g_beta'})
    const otherMembersDeferred=deferred<{members:ChatlensGroupMember[]}>()

    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[otherRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members'){
        if(payload.group_id==='g_alpha')return {members:sampleMembersAlpha}
        return otherMembersDeferred.promise
      }
      if(action==='chatlens_report'){
        return makeReport('run_other',{
          group_id:'g_beta',
          group_name:'历史群 Beta',
          repeaters:[
            {
              rank:1,
              sender_pseudonym:'u_0001',
              repeat_count:5,
              total_messages:20,
              by_kind:{media:0,forward:0,link:0,text:5,semantic:0},
              short_phrase_repeats:0,
              sample_evidence_ids:[],
            },
          ],
        })
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    // Trigger current-range members fetch for g_alpha
    await act(async()=>{await vi.advanceTimersByTimeAsync(150)})
    await flushMicrotasks()

    // Verify MemberPicker search input has aria-label and rows support keyboard Enter
    expect(screen.getByLabelText('搜索群成员')).toBeTruthy()
    const aliceRow=screen.getByText('Alice').closest('[role="button"]') as HTMLElement
    fireEvent.keyDown(aliceRow,{key:'Enter'})
    expect(screen.getByText('已选 1')).toBeTruthy()

    // Open g_beta report while g_beta members are still loading -> must NOT show Alice from g_alpha
    clickRecentRun('历史群 Beta')
    await flushMicrotasks()

    const repeatHeading=screen.getByText('高频复读 / 火星群友榜').closest('section') as HTMLElement
    expect(within(repeatHeading).queryByText('Alice')).toBeNull()
    expect(within(repeatHeading).getByText('u_0001')).toBeTruthy()

    otherMembersDeferred.resolve({
      members:[{sender_pseudonym:'u_0001',display_name:'BetaUser',message_count:20,last_active_at:1765300000}],
    })
    await flushMicrotasks()
    expect(within(repeatHeading).getByText('BetaUser')).toBeTruthy()
  })
})
