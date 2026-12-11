import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest'
import {act,fireEvent,render,screen,within} from '@testing-library/react'
import type {
  ChatlensEvidenceRecord,
  ChatlensGroup,
  ChatlensGroupMember,
  ChatlensPeriod,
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

  it('renders 24h and 7d activity distribution charts when non-zero', async ()=>{
    const doneRun=makeRun('run_dist','succeeded')
    const hours=Array.from({length:24},(_,i)=>i===21?14:i===9?5:0)
    const weekdays=[3,7,2,30,10,4,1]

    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report'){
        const base=makeReport('run_dist')
        const act=base.activity&&'activity' in base.activity?base.activity.activity:null
        return {
          ...base,
          activity:act?{
            activity:{
              ...act,
              hour_distribution:hours,
              weekday_distribution:weekdays,
            },
          }:base.activity,
        }
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    const hourList=screen.getByRole('list',{name:'24 小时发言分布'})
    expect(within(hourList).getByRole('listitem',{name:'21时 14 条'})).toBeTruthy()
    expect(within(hourList).getByRole('listitem',{name:'9时 5 条'})).toBeTruthy()

    const weekdayList=screen.getByRole('list',{name:'星期发言分布'})
    expect(within(weekdayList).getByRole('listitem',{name:'周一 3 条'})).toBeTruthy()
    expect(within(weekdayList).getByRole('listitem',{name:'周四 30 条'})).toBeTruthy()
    expect(within(weekdayList).getByRole('listitem',{name:'周日 1 条'})).toBeTruthy()
  })

  it('renders pending review section with Chinese relation labels and opens evidence', async ()=>{
    const doneRun=makeRun('run_review','succeeded')
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report')return makeReport('run_review',{
        media_near_candidates:[
          {
            candidate_id:'near_1',
            relation:'near_duplicate',
            score:0.94,
            reason:'aspect_changed',
            left_evidence_id:'ev_m1',
            right_evidence_id:'ev_m2',
          },
        ],
        uncertain_items:{
          media_near:[
            {
              candidate_id:'near_1',
              relation:'near_duplicate',
              left_evidence_id:'ev_m1',
              right_evidence_id:'ev_m2',
            },
          ],
          semantic:[
            {
              relation:'uncertain',
              similarity:0.81,
              reason:'high_ambiguity',
              left_evidence_id:'ev_s1',
              right_evidence_id:'ev_s2',
            },
          ],
          review_required_clusters:[
            {
              cluster_id:'sem_rev_1',
              representative_evidence_id:'ev_c1',
              member_evidence_ids:['ev_c1','ev_c2'],
              review_reasons:['mixed_signals'],
            },
          ],
        },
      })
      if(action==='chatlens_evidence')return {records:[]}
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    const reviewSection=screen.getByText('待复核：近重复与不确定项').closest('section') as HTMLElement
    expect(within(reviewSection).getByText('3 项')).toBeTruthy()
    expect(within(reviewSection).getByText('近似图片候选')).toBeTruthy()
    expect(within(reviewSection).getByText('相似度 0.94')).toBeTruthy()
    expect(within(reviewSection).getByText('不确定候选')).toBeTruthy()
    expect(within(reviewSection).getByText('相似度 0.81')).toBeTruthy()
    expect(within(reviewSection).getByText('需复核聚类')).toBeTruthy()

    const evidenceButtons=within(reviewSection).getAllByRole('button',{name:'查看证据'})
    fireEvent.click(evidenceButtons[0])
    await flushMicrotasks()

    expect(mockCall).toHaveBeenCalledWith('chatlens_evidence',expect.objectContaining({
      run_id:'run_review',
      evidence_ids:['ev_m1','ev_m2'],
    }))
  })

  it('fetches local meme thumbnails via chatlens_media_preview and handles unavailable fallback', async ()=>{
    const doneRun=makeRun('run_memes','succeeded')
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[doneRun]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_report')return makeReport('run_memes',{
        memes:[
          {
            cluster_id:'meme_ok',
            relation:'exact_duplicate',
            media_kinds:['image'],
            reuse_frequency:5,
            duplicate_occurrences:4,
            unique_sender_count:3,
            first_seen:'2026-12-10T01:00:00Z',
            last_seen:'2026-12-10T02:00:00Z',
            representative_evidence_id:'ev_meme_ok',
            member_evidence_ids:['ev_meme_ok'],
            member_ids_truncated:false,
            caption_variant_count:1,
            thumbnail_relative_path:'media/meme_ok.png',
          },
          {
            cluster_id:'meme_missing',
            relation:'same_meme_template',
            media_kinds:['sticker'],
            reuse_frequency:3,
            duplicate_occurrences:0,
            unique_sender_count:2,
            first_seen:'2026-12-10T03:00:00Z',
            last_seen:'2026-12-10T04:00:00Z',
            representative_evidence_id:'ev_meme_missing',
            member_evidence_ids:['ev_meme_missing'],
            member_ids_truncated:false,
            caption_variant_count:2,
            thumbnail_relative_path:'media/meme_missing.png',
          },
        ],
      })
      if(action==='chatlens_media_preview'){
        if(payload?.evidence_id==='ev_meme_ok'){
          return {
            run_id:'run_memes',
            evidence_id:'ev_meme_ok',
            available:true,
            data_url:'data:image/png;base64,AAAA',
            mime:'image/png',
            width:64,
            height:64,
            reason:null,
          }
        }
        return {
          run_id:'run_memes',
          evidence_id:payload?.evidence_id,
          available:false,
          data_url:null,
          mime:null,
          width:null,
          height:null,
          reason:'file_missing',
        }
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    clickRecentRun('测试群 Alpha')
    await flushMicrotasks()

    const img=screen.getByAltText('高频梗图缩略图') as HTMLImageElement
    expect(img.src).toBe('data:image/png;base64,AAAA')
    expect(screen.getByLabelText('暂无本地缩略图')).toBeTruthy()
    expect(mockCall).toHaveBeenCalledWith('chatlens_media_preview',{run_id:'run_memes',evidence_id:'ev_meme_ok'})
    expect(mockCall).toHaveBeenCalledWith('chatlens_media_preview',{run_id:'run_memes',evidence_id:'ev_meme_missing'})
  })

  it('paginates older periods without duplicates and resets on mode switch', async ()=>{
    const weekNew:ChatlensPeriod={
      kind:'week',
      start:'2026-12-07T00:00:00+08:00',
      end:'2026-12-14T00:00:00+08:00',
      time_range:{start:'2026-12-07T00:00:00+08:00',end:'2026-12-14T00:00:00+08:00'},
      timezone:'Asia/Shanghai',
      utc_offset_minutes:480,
      label:'2026 第 50 周',
      key:'week:2026-W50',
    }
    const weekBoundary:ChatlensPeriod={
      kind:'week',
      start:'2026-06-15T00:00:00+08:00',
      end:'2026-06-22T00:00:00+08:00',
      time_range:{start:'2026-06-15T00:00:00+08:00',end:'2026-06-22T00:00:00+08:00'},
      timezone:'Asia/Shanghai',
      utc_offset_minutes:480,
      label:'2026 第 25 周',
      key:'week:2026-W25',
    }
    const weekOlder:ChatlensPeriod={
      kind:'week',
      start:'2026-03-02T00:00:00+08:00',
      end:'2026-03-09T00:00:00+08:00',
      time_range:{start:'2026-03-02T00:00:00+08:00',end:'2026-03-09T00:00:00+08:00'},
      timezone:'Asia/Shanghai',
      utc_offset_minutes:480,
      label:'2026 第 10 周',
      key:'week:2026-W10',
    }
    const monthItem:ChatlensPeriod={
      kind:'month',
      start:'2026-12-01T00:00:00+08:00',
      end:'2027-01-01T00:00:00+08:00',
      time_range:{start:'2026-12-01T00:00:00+08:00',end:'2027-01-01T00:00:00+08:00'},
      timezone:'Asia/Shanghai',
      utc_offset_minutes:480,
      label:'2026 年 12 月',
      key:'month:2026-12',
    }

    let weekCalls=0
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[]}
      if(action==='chatlens_providers_status')return {available_ai_stages:[]}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_periods'){
        if(payload?.kind==='week'){
          weekCalls+=1
          if(weekCalls===1)return {periods:[weekBoundary,weekNew]}
          return {periods:[weekOlder,weekBoundary]}
        }
        return {periods:[monthItem]}
      }
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    fireEvent.click(screen.getByRole('button',{name:'按周'}))
    await flushMicrotasks()

    const loadOlderBtn=screen.getByRole('button',{name:'加载更早周期'})
    fireEvent.click(loadOlderBtn)
    await flushMicrotasks()

    const periodCalls=mockCall.mock.calls.filter(([a,p])=>a==='chatlens_periods'&&p.kind==='week')
    expect(periodCalls).toHaveLength(2)
    expect(periodCalls[1][1].end).toBe(periodCalls[0][1].start)

    const dropdown=screen.getByRole('button',{name:/选择报告周期/})
    fireEvent.keyDown(dropdown,{key:'ArrowDown'})
    await flushMicrotasks()
    const menuItems=screen.getAllByRole('menuitem')
    expect(menuItems).toHaveLength(3)
    expect(menuItems[0].textContent).toContain('2026 第 50 周')
    expect(menuItems[1].textContent).toContain('2026 第 25 周')
    expect(menuItems[2].textContent).toContain('2026 第 10 周')
    fireEvent.click(menuItems[0])
    await flushMicrotasks()

    // Switch to month resets week periods
    fireEvent.click(screen.getByRole('button',{name:'按月'}))
    await flushMicrotasks()
    expect(screen.getByRole('button',{name:/选择报告周期/}).textContent).toContain('2026 年 12 月')
  })

  it('gates embedding stage by available_ai_stages, stays offline by default, and forwards embedding when opted in', async ()=>{
    // 1) Unavailable: checkbox disabled + friendly hint, preview sends empty ai_stages
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[]}
      if(action==='chatlens_providers_status')return {available_ai_stages:['objective_roast']}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_preview')return makePreview()
      return {}
    })

    const {unmount}=render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    const disabledEmbeddingCheckbox=screen.getByRole('checkbox',{name:'语义向量检索（Embedding）'}) as HTMLButtonElement
    expect(disabledEmbeddingCheckbox.disabled).toBe(true)
    expect(disabledEmbeddingCheckbox.getAttribute('aria-checked')).toBe('false')
    expect(screen.getByText(/未配置时默认使用本地哈希召回/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button',{name:'预览覆盖范围'}))
    await flushMicrotasks()
    expect(mockCall).toHaveBeenCalledWith('chatlens_preview',expect.objectContaining({
      options:expect.objectContaining({ai_stages:[]}),
    }))
    unmount()

    // 2) Available: checkbox enabled, unchecked by default, forwards 'embedding' on preview & start when checked
    mockCall.mockReset()
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_groups')return {groups:sampleGroups}
      if(action==='chatlens_runs')return {runs:[]}
      if(action==='chatlens_providers_status')return {available_ai_stages:['embedding','objective_roast']}
      if(action==='chatlens_group_members')return {members:sampleMembersAlpha}
      if(action==='chatlens_preview'){
        const base=makePreview()
        return {
          ...base,
          consent:{
            ...base.consent,
            network_required:true,
            requested_ai_stages:payload?.options?.ai_stages||[],
            available_ai_stages:['embedding','objective_roast'],
          },
        }
      }
      if(action==='chatlens_start')return {run_id:'run_emb'}
      if(action==='chatlens_status')return makeRun('run_emb','succeeded')
      if(action==='chatlens_report')return makeReport('run_emb')
      return {}
    })

    render(<AnalyticsPage library={library} onConnect={vi.fn()} onImport={vi.fn()}/>)
    await flushMicrotasks()

    const enabledEmbeddingCheckbox=screen.getByRole('checkbox',{name:'语义向量检索（Embedding）'}) as HTMLButtonElement
    expect(enabledEmbeddingCheckbox.disabled).toBe(false)
    expect(enabledEmbeddingCheckbox.getAttribute('aria-checked')).toBe('false')

    fireEvent.click(enabledEmbeddingCheckbox)
    expect(enabledEmbeddingCheckbox.getAttribute('aria-checked')).toBe('true')

    fireEvent.click(screen.getByRole('button',{name:'预览覆盖范围'}))
    await flushMicrotasks()

    expect(mockCall).toHaveBeenCalledWith('chatlens_preview',expect.objectContaining({
      options:expect.objectContaining({ai_stages:['embedding']}),
    }))

    fireEvent.click(screen.getByRole('checkbox',{name:/我已确认覆盖范围/}))
    fireEvent.click(screen.getByRole('button',{name:'开始分析'}))
    await flushMicrotasks()

    expect(mockCall).toHaveBeenCalledWith('chatlens_start',expect.objectContaining({
      options:expect.objectContaining({ai_stages:['embedding']}),
    }))
  })
})
