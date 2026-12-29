import {useEffect, useState} from 'react'
import {ArrowUpRight, AudioLines, BookOpen, ChevronRight, Download, FileArchive, FolderOpen, Import, Info, Palette, Puzzle, Send, ShieldCheck, Trash2, X} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {AnimatedCollapse} from '@/components/ui/animated-collapse'
import {Dialog, DialogContent, DialogTitle, DialogDescription, useDialogTriggerShape} from '@/components/ui/dialog'
import {Progress} from '@/components/ui/progress'
import {Switch} from '@/components/ui/switch'
import {Loader} from '@/components/ui/loader'
import {toast} from '@/components/ui/toast'
import {call} from './native'
import {formatBytes} from './formatBytes'
import './plugins.css'

const phases = {downloading:'正在下载', verifying:'正在校验', installing:'正在安装', removing:'正在卸载', cancelling:'正在取消'}
export type Plugin = {
  id:string; name:string; description:string; version:string; size:number; installedSize:number
  installed:boolean; enabled:boolean; supported?:boolean; incompatibility?:string; unlisted?:boolean
  type?:string; local?:boolean; author?:string; source?:string; manualUrl?:string; light?:string; dark?:string
  checking?:boolean; updateVersion?:string; checkError?:string; checkedAt?:number
  phase?:keyof typeof phases | 'idle' | 'error'; progress?:number; error?:string
}
const inProgress = (p:Plugin):p is Plugin & {phase:keyof typeof phases} => !!p.phase && p.phase in phases
export const pluginUpdate = (p:Plugin) => p.installed && !p.local && !p.unlisted && p.updateVersion

export function voiceEnabled(plugins:Plugin[]) {
  return plugins.some(p=>p.id==='sensevoice' && p.enabled && p.supported!==false && !inProgress(p))
}

export function notifyPluginChanges(previous:Plugin[]=[], current:Plugin[]=[]) {
  for (const old of previous) {
    if (old.installed&&!current.some(p=>p.id===old.id))
      toast.success(old.name+'插件已卸载',{id:'plugin-'+old.id,duration:2400})
  }
  for (const plugin of current) {
    const before=previous.find(p=>p.id===plugin.id)
    const id='plugin-'+plugin.id
    if (!before) {
      if (plugin.installed) toast.success(plugin.name+'插件已安装',{id,duration:2400})
      continue
    }
    if (plugin.phase==='error' && (before.phase!=='error'||before.error!==plugin.error))
      toast.error(plugin.name+'插件操作未完成',{id,description:plugin.error})
    else if (before.installed!==plugin.installed)
      toast.success(plugin.name+(plugin.installed?'插件已安装':'插件已卸载'),{id,duration:2400})
  }
}

const wave = [6,10,7,14,20,11,8,13,24,38,22,12,13,19,28,42,62,47,27,36,22,13,8,10,26,44,34,21,15,19,29,46,70,54,30,20,34,24,12,9,14,21,13,7,10,6]
function VoiceWave() {
  return <svg className="plugin-wave" viewBox="0 0 276 80" aria-hidden="true">
    {wave.map((height,i)=><rect key={i} x={i*6} y={40-height/2} width="3" height={height} rx="1.5"/>)}
  </svg>
}

function AnnualCard({enabled,pending,onChange}:{enabled:boolean;pending:boolean;onChange:(checked:boolean)=>void}) {
  return <section className="settings-card plugin-card" aria-label="个人与双人年报">
    <header className="relative flex items-center gap-4">
      <span className="plugin-symbol"><BookOpen size={26}/></span>
      <div className="min-w-0">
        <h3 className="text-base font-semibold">个人与双人年报</h3>
        <p className="mt-1 text-xs text-muted-foreground">内置 · 随软件更新</p>
      </div>
      <svg className="plugin-wave plugin-yearline" viewBox="0 0 246 84" aria-hidden="true">
        <g fill="none" stroke="currentColor" strokeLinecap="round">
          <path d="M23 69H223" strokeDasharray="1 9" strokeWidth="3" opacity=".55"/>
          <path pathLength="1" d="M0 52C36 54 43 27 68 27S102 58 128 58S165 34 191 34S220 52 246 50" strokeWidth="3" opacity=".54"/>
          <path pathLength="1" d="M0 67C31 66 40 46 65 46S96 53 115 39S137 14 158 14S188 57 246 27" strokeWidth="4"/>
        </g>
        <circle cx="68" cy="27" r="5" opacity=".72"/>
        <circle cx="128" cy="58" r="4" opacity=".72"/>
        <circle cx="158" cy="14" r="12" opacity=".2"/>
        <circle cx="158" cy="14" r="6"/>
      </svg>
    </header>
    <p className="mt-5 text-[13px] leading-relaxed text-muted-foreground">回顾一年的聊天日历、活跃时段和常聊好友，也可以和一位好友生成双人年报。所有统计均在本机完成。</p>
    <footer className="mt-auto flex min-h-9 items-center pt-5">
      <label className="flex items-center gap-2.5 text-[13px] has-[:enabled]:cursor-pointer">
        <Switch aria-label="启用个人与双人年报" checked={enabled} disabled={pending} onCheckedChange={onChange}/>
        {enabled?'已启用':'已停用'}
      </label>
    </footer>
  </section>
}

type Props={plugins:Plugin[]; annualEnabled:boolean; onAnnualSaved:(enabled:boolean)=>void; onChanged:()=>Promise<void>; onAction:(action:string,payload:Record<string,string>)=>void}
export function PluginsPage({plugins,annualEnabled,onAnnualSaved,onChanged,onAction}:Props) {
  const [pending,setPending]=useState(false)
  const [manualCheck,setManualCheck]=useState('')
  const [importOpen,setImportOpen]=useState(false)
  const [importShape,recordImport]=useDialogTriggerShape()
  const [removeShape,recordRemove]=useDialogTriggerShape()
  const [removing,setRemoving]=useState<Plugin>()
  const [removeOpen,setRemoveOpen]=useState(false)
  const busy=pending||plugins.some(inProgress)
  const checking=plugins.some(p=>p.id===manualCheck && p.checking)
  useEffect(()=>{
    if (!manualCheck||pending||checking) return
    const timer=window.setTimeout(()=>setManualCheck(''),3000)
    return ()=>window.clearTimeout(timer)
  },[manualCheck,pending,checking])

  async function act(action:string,payload:Record<string,unknown>) {
    if (pending) return
    setManualCheck(action==='plugin_check'?String(payload.id):'')
    setPending(true)
    try {
      const result=await call(action,payload)
      if (result?.cancelled) return
      if (action==='settings') {
        if(result?.annual_enabled!==payload.annual_enabled)throw new Error('年报设置未保存，请重试。')
        onAnnualSaved(result.annual_enabled)
        return
      }
      setImportOpen(false)
      setRemoveOpen(false)
      await onChanged()
    } catch (error) {
      setManualCheck('')
      toast.error('插件操作未完成',{description:(error as Error).message})
    } finally {
      setPending(false)
    }
  }

  const cards: (Plugin|null)[]=[...plugins]
  cards.splice(plugins.findIndex(p=>p.id==='sensevoice')+1,0,null)
  return <div className="page-shell">
    <header className="page-heading">
      <h2>插件</h2>
      <div className="flex flex-wrap items-center gap-2.5">
        <Button variant="outline" onClick={()=>onAction('source',{name:'plugin_submit'})}>
          <Send/>投稿插件
        </Button>
        <Button variant="outline" onClick={event=>{recordImport(event);setImportOpen(true)}} disabled={busy}>
          <Import/>本地导入
        </Button>
      </div>
    </header>

    <div className="plugin-list">
      {cards.map(p=>{
        if(!p)return <AnnualCard key="builtin:annual" enabled={annualEnabled} pending={pending}
          onChange={enabled=>act('settings',{annual_enabled:enabled})}/>
        if (p.unlisted&&!p.installed) return null
        const voice=p.id==='sensevoice', theme=p.type==='theme', source=p.author&&p.source
        const Icon=voice ? AudioLines : theme ? Palette : Puzzle
        const working=inProgress(p)
        const next=pluginUpdate(p)
        const release=next||p.version
        const manualDownload=p.manualUrl&&
          <Button variant="outline" title={`从 GitHub 下载${p.name} v${release}`}
            onClick={()=>onAction('online_open_link',{url:p.manualUrl!})}>手动下载</Button>
        const updateLabel=p.checking?'正在检查插件更新':next?`更新至 v${next}`:p.checkError?'重新检查插件更新':'检查插件更新'
        const feedback=p.unlisted||manualCheck!==p.id?'':pending||p.checking?'正在检查…':next?`发现新版 v${next}`:p.checkError?'检查失败，请重试':'已是最新版本'
        const progress=Math.max(0,Math.min(100,p.progress||0))
        return <section key={p.id} className="settings-card plugin-card" aria-label={p.name}>
          <header className="relative flex items-center gap-4">
            <span className="plugin-symbol" style={theme?{backgroundImage:'none',backgroundColor:p.light,color:p.dark}:undefined}><Icon size={26}/></span>
            <div className="min-w-0">
              <h3 className="truncate text-base font-semibold" title={p.name}>{p.name}</h3>
              <p className="mt-1 flex items-center text-xs text-muted-foreground">
                {source&&<button type="button" className="inline-flex min-w-0 items-center gap-0.5 rounded hover:text-primary"
                  title={'查看 @'+p.author+' 的源码'} onClick={()=>onAction('online_open_link',{url:source})}>
                  <span className="truncate">@{p.author}</span><ArrowUpRight size={13} className="shrink-0"/>
                </button>}
                <span className="shrink-0">{voice?'SenseVoice Small · ':p.local?'本地主题 · ':source?'\u00a0· ':''}v{p.version}</span>
              </p>
            </div>
            {voice&&<VoiceWave/>}
          </header>
          <p className="mt-5 [overflow-wrap:anywhere] text-[13px] leading-relaxed text-muted-foreground">{voice&&p.installed
            ? '导出会话或收藏时，可选「语音和文字」或「仅文字」。转写会延长导出时间。'
            : p.description}</p>
          {theme&&!p.incompatibility&&<div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1"><ShieldCheck size={14}/>无需数据权限</span>
            <span>启用后在「设置 → 外观」中选择</span>
          </div>}
          <AnimatedCollapse open={working&&p.phase!=='removing'}>
            <div className="pt-5">
              <Progress aria-label={p.name+'插件进度'} value={progress} shimmer={working}
                className="h-1.5 bg-primary/10 dark:bg-primary/15 [&_[data-slot=progress-indicator]]:bg-primary"/>
            </div>
          </AnimatedCollapse>
          {p.incompatibility&&<p role="alert" className="pt-3 text-[13px] leading-relaxed text-red-600 dark:text-red-400">{p.incompatibility}</p>}
          {p.phase==='error'&&p.error&&p.error!==p.incompatibility&&<p role="alert" className="pt-3 break-words text-xs leading-relaxed text-red-600 dark:text-red-400">{p.error}</p>}
          <footer className="mt-auto flex min-h-9 flex-wrap items-center justify-between gap-3 pt-5">
            {working ? <>
              <span role="status" className="inline-flex items-center gap-2 text-[13px] text-primary tabular-nums">
                <Loader size={14}/>{phases[p.phase]}{p.phase!=='removing'&&p.phase!=='cancelling'&&' · '+Math.floor(progress)+'%'}
              </span>
              {p.phase!=='removing'&&<Button key="cancel" variant="outline" disabled={pending||p.phase==='cancelling'} onClick={()=>act('plugin_cancel',{id:p.id})}>取消</Button>}
            </> : p.installed ? <>
              <div className="flex flex-wrap items-center gap-2.5">
                <label className="flex items-center gap-2.5 text-[13px] has-[:enabled]:cursor-pointer">
                  <Switch aria-label={'启用'+p.name} checked={p.enabled&&p.supported!==false} disabled={busy||p.supported===false}
                    onCheckedChange={enabled=>act('plugin_toggle',{id:p.id,enabled})}/>
                  {p.incompatibility?'暂不兼容':p.supported===false?'当前系统不支持':p.enabled?'已启用':'已停用'}
                </label>
                <span aria-live="polite" className="text-xs text-muted-foreground" title={feedback&&p.checkError||undefined}>
                  {feedback||(p.installedSize>0&&'占用 '+formatBytes(p.installedSize))}
                </span>
              </div>
              <div className="ml-auto flex items-center gap-2">
                {manualDownload}
                {!p.local&&!p.unlisted&&<button type="button" className={'online-update-shortcut'+(next?' available':'')}
                  title={updateLabel} aria-label={updateLabel} aria-busy={!!p.checking}
                  disabled={busy||p.checking}
                  onClick={()=>next?act('plugin_update',{id:p.id,version:next}):act('plugin_check',{id:p.id})}>
                  {p.checking?<Loader/>:<Download size={16}/>}
                  {next&&<i className="online-update-dot" aria-hidden="true"/>}
                </button>}
                <Button key="remove" variant="ghost" className="text-muted-foreground hover:text-red-600 dark:hover:text-red-400"
                  onClick={event=>{recordRemove(event);setRemoving(p);setRemoveOpen(true)}} disabled={busy}>
                  <Trash2/>卸载
                </Button>
              </div>
            </> : <>
              <span className="text-xs text-muted-foreground tabular-nums">
                {p.incompatibility?'暂不兼容':p.supported===false?'当前系统不支持':<>下载 {formatBytes(p.size)}{p.installedSize>0&&' · 安装后 '+formatBytes(p.installedSize)}</>}
              </span>
              <div className="ml-auto flex items-center gap-2.5">
                {manualDownload}
                <Button disabled={busy||p.supported===false} onClick={()=>act('plugin_install',{id:p.id})}>
                  <Download/>{p.phase==='error'?'重新下载':'在线安装'}
                </Button>
              </div>
            </>}
          </footer>
        </section>
      })}
    </div>

    {plugins.some(p=>!p.local&&!p.unlisted&&(!p.installed||pluginUpdate(p)))&&<div className="mt-5 flex items-start gap-2 text-xs leading-5 text-muted-foreground">
      <Info className="mt-0.5 size-4 shrink-0"/>
      <p>在线安装使用 Cloudflare。网络不稳导致下载失败或卡住时，可从 GitHub 手动下载后导入。</p>
    </div>}

    <Dialog open={importOpen} onOpenChange={open=>{if(!pending)setImportOpen(open)}}>
      <DialogContent frosted triggerShape={importShape} className="w-[calc(100%_-_2rem)] max-w-md p-6">
        <div className="flex items-center justify-between gap-3">
          <DialogTitle>本地导入插件</DialogTitle>
          <Button variant="ghost" size="icon" className="size-7 -mr-1" aria-label="关闭" disabled={pending} onClick={()=>setImportOpen(false)}><X/></Button>
        </div>
        <DialogDescription>可导入官方插件或自制配色主题。主题只需 plugin.json 和 LICENSE。</DialogDescription>
        <div className="mt-5 grid gap-2.5">
          {([{kind:'zip',title:'选择 ZIP 压缩包',icon:FileArchive},{kind:'folder',title:'选择已解压的文件夹',icon:FolderOpen}] as const).map(({kind,title,icon:Icon})=>
            <Button key={kind} variant="outline" className="h-14 rounded-2xl justify-start gap-3 has-[>svg]:px-4"
              disabled={busy} onClick={()=>act('plugin_import',{kind})}>
              <Icon className="size-5 text-primary"/>{title}<ChevronRight className="ml-auto text-muted-foreground"/>
            </Button>)}
        </div>
      </DialogContent>
    </Dialog>
    <Dialog open={removeOpen} onOpenChange={open=>{if(!pending)setRemoveOpen(open)}}>
      <DialogContent frosted triggerShape={removeShape} className="w-[calc(100%_-_2rem)] max-w-md p-6">
        <DialogTitle className="[overflow-wrap:anywhere]">卸载「{removing?.name}」？</DialogTitle>
        <DialogDescription className="mt-3 leading-relaxed">
          将移除本机上的插件文件，已导出的内容会保留。{removing?.id==='sensevoice'&&'转写缓存可在「设置」的「缓存与存储」中清理。'}
        </DialogDescription>
        <div className="mt-6 flex justify-end gap-2">
          <Button variant="ghost" disabled={pending} onClick={()=>setRemoveOpen(false)}>取消</Button>
          <Button className="bg-red-600 text-white hover:bg-red-700" disabled={busy} onClick={()=>act('plugin_uninstall',{id:removing?.id})}>确认卸载</Button>
        </div>
      </DialogContent>
    </Dialog>
  </div>
}
