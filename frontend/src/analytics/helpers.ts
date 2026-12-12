import type {
  ChatlensActivity,
  ChatlensActivityPayload,
  ChatlensBanterStyle,
} from '@/types/chatlens'

export const card='rounded-2xl border border-border bg-card p-5 space-y-4'
export const subCard='rounded-xl border border-border bg-muted/25 p-3 space-y-1.5'
export const metricTile='rounded-xl bg-muted/35 px-3 py-2.5'
export const pillTag='rounded-full bg-muted px-2.5 py-0.5 text-xs text-muted-foreground'

export const runLabels:Record<string,string>={
  queued:'排队中',
  running:'分析中',
  succeeded:'已完成',
  partial:'部分完成',
  failed:'失败',
  cancelled:'已取消',
  interrupted:'已中断',
}

export const stageLabels:Record<string,string>={
  pending:'等待',
  running:'运行中',
  succeeded:'完成',
  failed:'失败',
  skipped:'跳过',
  cancelled:'取消',
  interrupted:'中断',
}

export const coverageFlags:Record<string,string>={
  no_messages:'没有消息',
  missing_media:'部分媒体缺失',
  unsupported_media:'存在不支持的媒体',
  failed_media:'部分媒体读取失败',
  not_requested_media:'媒体未请求（SQLite 直读模式）',
  snapshot_diagnostics:'快照诊断信息',
  run_diagnostics:'存在运行诊断',
}

export const dataCategories:Record<string,string>={
  message_text:'消息文本',
  sender_pseudonyms:'发送者化名',
  timestamps:'时间戳',
  media_metadata:'媒体元数据',
  link_titles:'链接标题',
}

export const clusterLabels:Record<string,string>={
  media:'图片 / 表情',
  forwards:'合并转发记录',
  text:'文本',
  short_phrases:'短句',
  links:'链接',
  semantic:'语义',
}

export const typeKindLabels:Record<string,string>={
  media:'图片 / 表情',
  forward:'合并转发记录',
  text:'文本消息',
  link:'链接分享',
  semantic:'语义近似',
}

export const separateCountLabels:Record<string,string>={
  short_phrase_duplicate_occurrences:'队形短句复读',
  meme_template_clusters:'同模板改字组',
  meme_template_occurrences:'同模板改字次',
  near_duplicate_candidates:'近似图片候选',
  same_event_update_count:'同事件进展更新',
  contradictory_count:'前后信息矛盾',
  uncertain_count:'待定候选',
  review_required_duplicate_occurrences:'需复核聚类',
}

export const aiStageOptions=[
  {id:'jev',label:'Jev 语义判重与事件演进',desc:'识别同义复述、同事件进展与前后矛盾'},
  {id:'objective_roast',label:'LLM 客观总结与多风格打趣',desc:'生成客观概要并解锁 4 种群友打趣风'},
  {id:'topics',label:'LLM 热门话题归纳',desc:'按时段提炼群内主要讨论议题'},
  {
    id:'embedding',
    label:'语义向量检索（Embedding）',
    desc:'使用已配置的向量模型替代本地哈希召回（发送前脱敏）',
    hint:'使用已配置的向量模型替代本地哈希召回（发送前脱敏）',
  },
] as const

export const fallbackBanterStyles:ChatlensBanterStyle[]=[
  {id:'playful',label:'温和调侃'},
  {id:'mars_rescue',label:'火星救援播报'},
  {id:'award_ceremony',label:'群聊颁奖词'},
  {id:'luxun',label:'鲁迅文风'},
]

export const sectionStatusLabels:Record<string,string>={
  available:'已生成',
  partial:'部分覆盖',
  unavailable:'未生成',
  disabled:'未启用',
  failed:'执行失败',
}

export function localInput(date:Date){
  const time=[date.getHours(),date.getMinutes()].map(value=>String(value).padStart(2,'0')).join(':')
  return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}T${time}`
}

export function initialRange(){
  const end=new Date(),start=new Date(end.getTime()-29*86400000)
  return {start:localInput(start),end:localInput(end)}
}

export function toIso(value:string,end=false){
  if(!value)return undefined
  const date=new Date(value)
  if(Number.isNaN(date.getTime()))return undefined
  return new Date(date.getTime()+(end?60000:0)).toISOString()
}

export function percent(value:number|null|undefined){
  return value==null?'—':`${Math.round(value*100)}%`
}

export function timeText(value:string|null|undefined){
  if(!value)return '—'
  const date=new Date(value)
  return Number.isNaN(date.getTime())?'—':date.toLocaleString('zh-CN',{hour12:false})
}

export function runVariant(status:string):'secondary'|'destructive'|'outline'{
  if(status==='succeeded')return 'secondary'
  if(status==='failed')return 'destructive'
  return 'outline'
}

export function isTerminal(status:string){
  return ['succeeded','partial','failed','cancelled','interrupted'].includes(status)
}

export function clusterEvidence(item:Record<string,unknown>){
  const ids:string[]=[]
  for(const key of ['representative_evidence_id','left_evidence_id','right_evidence_id']){
    const val=item[key]
    if(typeof val==='string'&&val&&!ids.includes(val))ids.push(val)
  }
  const members=item.member_evidence_ids
  if(Array.isArray(members))for(const id of members)if(typeof id==='string'&&id&&!ids.includes(id))ids.push(id)
  return ids.slice(0,8)
}

export function clusterCount(item:Record<string,unknown>){
  for(const value of [item.occurrence_count,item.reuse_frequency,item.member_evidence_ids]){
    if(typeof value==='number'&&Number.isFinite(value))return value
    if(Array.isArray(value))return value.length
  }
  return 0
}

export function banterEntryKey(target:string,style:string){
  return target==='__group__'?`group:${style}`:`member:${target}:${style}`
}

export function shortDateText(unixSeconds:number|null|undefined){
  if(typeof unixSeconds!=='number'||!Number.isFinite(unixSeconds)||unixSeconds<=0)return ''
  const date=new Date(unixSeconds*1000)
  if(Number.isNaN(date.getTime()))return ''
  const mm=String(date.getMonth()+1).padStart(2,'0')
  const dd=String(date.getDate()).padStart(2,'0')
  if(date.getFullYear()===new Date().getFullYear())return `${mm}/${dd}`
  return `${String(date.getFullYear()).slice(-2)}/${mm}/${dd}`
}

export function senderName(pseudo:string|null|undefined,labels:Record<string,string>){
  if(!pseudo)return '未知发送者'
  return labels[pseudo]||pseudo
}

export function resolveChatlensActivity(payload:ChatlensActivityPayload):ChatlensActivity|null{
  if(!payload)return null
  if('activity' in payload)return payload.activity??null
  return payload
}
