import {useEffect,useRef,useState,type ReactNode} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {ArrowRight,BookOpen,Check,CheckCircle2,Copy,Download,FolderHeart,Image,Images,MessageCircle,RefreshCw,Smile,Sticker,X} from 'lucide-react'
import {WindowControls,WindowDragRegion} from '@/components/ui/window-controls'
import {Button} from '@/components/ui/button'
import {toast} from '@/components/ui/toast'
import {call} from './native'
import './asset-tutorial.css'

type Kind='moments'|'stickers'|'favorites'|'app'
const shownThisSession=new Set<Kind>()

// Give the compositor a frame to paint the full-screen guide before its entrance starts.
export function prepareTutorial(node:HTMLDivElement|null){
  if(!node||matchMedia('(prefers-reduced-motion: reduce)').matches)return
  node.dataset.preparing=''
  requestAnimationFrame(async()=>{
    if(!node.isConnected)return
    await document.fonts.ready
    // A cold WebView can queue frames before its first paint. Bound the wait
    // for hosts without paint timing, and let the illustration layers settle.
    const warmupFrames=node.querySelector('.tutorial-steps')?4:1
    let frames=0
    const start=()=>{
      if(!node.isConnected)return
      frames++
      if(frames<warmupFrames||(frames<8&&!performance.getEntriesByType('paint').length)){
        requestAnimationFrame(start)
        return
      }
      delete node.dataset.preparing
    }
    requestAnimationFrame(start)
  })
}

// Startup and first display must use the same answer, even after tutorial_seen is saved.
let startupStatus:Promise<{seen:boolean}>|undefined
export function appTutorialStatus(){
  return startupStatus??=call('tutorial_status',{kind:'app'}).catch(()=>({seen:false}))
}

/** Read first; acknowledge only when shown, so a cancelled React mount loses nothing. */
export function useAssetTutorial(kind:Kind,enabled=true){
  const [open,setOpen]=useState(false)
  const [checked,setChecked]=useState(false)
  useEffect(()=>{
    let stopped=false
    if(enabled&&shownThisSession.has(kind))setChecked(true)
    const showIfNeeded=(seen:boolean)=>{
      if(stopped)return
      setChecked(true)
      if(!seen&&!shownThisSession.has(kind)){shownThisSession.add(kind);setOpen(true)}
    }
    if(enabled&&!shownThisSession.has(kind))void (kind==='app'?appTutorialStatus():call('tutorial_status',{kind}))
      .then(result=>showIfNeeded(result.seen===true)).catch(()=>showIfNeeded(false))
    return()=>{stopped=true}
  },[kind,enabled])
  useEffect(()=>{
    if(!open)return
    shownThisSession.add(kind)
    void call('tutorial_seen',{kind}).catch(error=>toast.warning('教程显示记录未保存',{description:(error as Error).message}))
  },[open,kind])
  return {open,checked,show:()=>{shownThisSession.add(kind);setOpen(true)},close:()=>setOpen(false)}
}

function FlowArrow(){return <svg className="tutorial-flow-arrow" viewBox="0 0 48 40" aria-hidden="true"><path className="flow-path" d="M3 29C16 8 29 8 42 21"/><path d="m32 22 11 1-2-11"/></svg>}
function TinyLandscape({index=0}:{index?:number}){return <svg viewBox="0 0 90 74" className={'tiny-landscape landscape-'+index} aria-hidden="true"><rect width="90" height="74" rx="4"/><circle cx={index%2?25:66} cy="20" r="8"/><path d="M0 60 28 29 51 55 69 38 90 61V74H0Z"/></svg>}
function MockTitle({children}:{children:ReactNode}){return <div className="tutorial-mock-title"><span className="mock-dots"><i/><i/><i/></span><span>{children}</span></div>}

export function BrowseIllustration({kind}:{kind:Kind}){
  const sticker=kind==='stickers'
  if(kind==='favorites')return <div className="tutorial-illustration browse-illustration"><div className="tutorial-mock-window browse-window"><MockTitle><BookOpen size={12}/>微信 · 收藏</MockTitle><div className="mock-categories">{['想保存的文章','聊天记录合集','图片、文件和语音'].map(name=><div key={name}><FolderHeart size={16}/>{name}</div>)}</div><div className="mock-updated"><CheckCircle2 size={13}/>打开内容，等待附件加载</div></div><span className="illustration-note">先在电脑微信打开收藏</span></div>
  return <div className="tutorial-illustration browse-illustration"><div className="tutorial-mock-window browse-window">
    <MockTitle><MessageCircle size={12}/>{sticker?'微信 · 表情':'微信 · 朋友圈'}</MockTitle>
    {sticker?<><div className="mock-tabs"><span className="chosen">收藏</span><span>表情专辑</span><span>＋</span></div><div className="mock-emojis">{['😊','✨','🐱','😎','🌷','🥳','🐼','💜','🍀'].map((emoji,index)=><span key={index}>{emoji}</span>)}</div></>:<><div className="mock-profile"><span className="mock-avatar"><Smile size={18}/></span><div><b>想保存的内容</b><div className="mock-text-line"/></div></div><div className="mock-photos">{Array.from({length:6},(_,i)=><TinyLandscape index={i} key={i}/>)}</div><div className="mock-range-tags"><span>目标日期</span><span>好友主页</span><span>我的朋友圈</span></div></>}
  </div><span className="illustration-note">先在电脑微信打开</span></div>
}

export function RefreshIllustration({kind}:{kind:Kind}){
  return <div className="tutorial-illustration refresh-illustration"><div className="tutorial-mock-window refresh-window">
    <MockTitle>Moect · {kind==='moments'?'朋友圈':kind==='favorites'?'收藏':'表情包'}</MockTitle>
    <div className="mock-refresh-row"><span className="mock-heading">{kind==='moments'?<Images size={16}/>:<Sticker size={16}/>}本地内容</span><span className="mock-refresh-target"><RefreshCw size={12}/>刷新资源快照</span></div>
    <div className="refresh-callout"><svg viewBox="0 0 86 33" aria-hidden="true"><path d="M3 27C28 33 59 23 76 3m-12 2 14-3-1 14"/></svg><span>回来点这里</span></div>
    <div className="mock-updated-list">{[0,1].map(i=><div key={i}><span className="mock-avatar small">{kind==='moments'?<Image size={13}/>:<Smile size={13}/>}</span><span className="mock-skeleton"><i/><i/></span><Check size={12}/></div>)}</div>
    <div className="mock-updated"><CheckCircle2 size={13}/>新的内容出现了</div>
  </div></div>
}

export function ExportIllustration({kind}:{kind:Kind}){
  const sticker=kind==='stickers'
  if(kind==='favorites')return <div className="tutorial-illustration export-illustration"><div className="tutorial-mock-window export-window"><MockTitle>选好收藏，保存下来</MockTitle><div className="mock-categories">{['文章','聊天记录','语音与附件'].map(name=><div key={name} className="selected"><Check size={12}/>{name}</div>)}</div><div className="mock-export-button"><Download size={13}/>导出所选收藏</div></div><div className="mock-saved-file"><FolderHeart size={19}/><span>HTML + Markdown</span><CheckCircle2 size={14}/></div></div>
  return <div className="tutorial-illustration export-illustration"><div className="tutorial-mock-window export-window">
    <MockTitle>选好范围，保存下来</MockTitle>
    {sticker?<div className="mock-categories">{['收藏的表情','喜欢的专辑','其他专辑'].map((name,i)=><div key={name} className={i<2?'selected':''}><span>{i<2&&<Check size={11}/>}</span><Smile size={14}/>{name}</div>)}</div>:<><div className="mock-tabs"><span className="chosen">我的</span><span>公共</span><span>指定账号</span></div><div className="mock-date"><span>▦</span>日期按需选择</div><div className="mock-result"><TinyLandscape index={2}/><span className="mock-skeleton"><i/><i/></span></div></>}
    <div className="mock-export-button"><Download size={13}/>{sticker?'导出所选分类':'导出所选朋友圈'}</div>
  </div><div className="mock-saved-file"><FolderHeart size={19}/><span>{sticker?'我的表情包':'朋友圈.html'}</span><CheckCircle2 size={14}/></div></div>
}

// Text only, from Moect issue #63. The tutorial never runs a script.
const momentsPrompt=`仅适用于 Windows。请先确认是我本人的账号或已获账号本人同意，否则停止。自动翻页可能触发微信限制。
请帮我把电脑微信里【我本人的 / 已获本人同意的】朋友圈高清图补进本地缓存，之后我用 Moect 导出。
1. 我已经打开朋友圈窗口。请写一个本机脚本，用 PostMessage 向该窗口的 Qt 子窗口发送 WM_MOUSEWHEEL，在后台慢速滚动列表。
2. 每次滚 3 到 5 格，停 1.6 到 2.9 秒；每几分钟休息 25 到 80 秒。不要点击，不要点开图片，不要读取微信内存或密钥。
3. 每 20 秒统计 cache/年-月/Sns/Img 新增的文件数，写进日志。
4. 微信到前台、窗口变化、画面不动、到达目标月份时自动停止；一旦出现验证或限制提示，立即停止并告诉我，不要重试。
5. 先只翻两到三个月就停下，让我在 Moect 刷新快照、预览抽查。确认高清比例后，再继续翻剩下的部分。`

function MomentsPrompt(){
  const [status,setStatus]=useState<'ready'|'copied'|'manual'>('ready')
  const fallback=useRef<HTMLTextAreaElement>(null)
  useEffect(()=>{
    if(status==='manual')fallback.current?.select()
    if(status==='copied'){
      const timer=setTimeout(()=>setStatus('ready'),2500)
      return()=>clearTimeout(timer)
    }
  },[status])
  async function copy(){
    try{
      await navigator.clipboard.writeText(momentsPrompt)
      setStatus('copied')
    }catch{
      setStatus('manual')
    }
  }
  return <div className="tutorial-moments-prompt">
    <div>
      <p>用 AI 辅助翻页（仅限 Windows）</p>
      <small id="moments-prompt-risk">自动翻页可能触发微信限制，请先征得账号本人同意。</small>
    </div>
    <Button type="button" variant="secondary" size="sm" className="min-w-32 text-xs" aria-describedby="moments-prompt-risk" onClick={copy}>
      {status==='copied'?<Check/>:<Copy/>}<span aria-live="polite">{status==='copied'?'已复制提示词':'复制 AI 提示词'}</span>
    </Button>
    {status==='manual'&&<label>无法访问剪贴板，请手动复制下方提示词。
      <textarea readOnly ref={fallback} aria-label="朋友圈 AI 提示词" rows={5} value={momentsPrompt}/>
    </label>}
  </div>
}

export function ResourceButtonGuide({kind}:{kind:Kind}){
  const sticker=kind==='stickers'
  return <div className="tutorial-button-guide">
    {kind==='app'&&<section><MessageCircle/><div><small>聊天或语音没更新</small><h3>重新连接并整理</h3><p>重新读取本机记录，更新会话和语音。</p></div></section>}
    <section className={kind==='moments'?'tutorial-moments-guide':undefined}>
      <RefreshCw/><div><small>{sticker?'少了表情分类':kind==='app'?'朋友圈或表情内容没更新':kind==='favorites'?'少了收藏，或收藏语音没更新':'少了朋友圈内容'}</small><h3>刷新资源快照</h3><p>{sticker?'先在微信打开对应分类，再点它，更新分类和数量。':kind==='favorites'?'先在微信打开收藏、下载附件或播放语音，再点它，更新收藏及语音快照。':'在微信浏览后点它，让刚加载的内容出现在列表里。'}</p></div>
      {kind==='moments'&&<MomentsPrompt/>}
    </section>
    {sticker&&<section><Download/><div><small>提前准备所选分类的表情文件</small><h3>缓存所选表情资源</h3><p>先用本机文件，缺少时尝试下载。也可直接导出，并勾选尝试下载。</p></div></section>}
  </div>
}

export function TutorialTopBar({label}:{label:string}){
  return <header className="tutorial-topbar">
    <span className="tutorial-brand"><img src="./icon.svg" alt=""/>Moect</span>
    <span className="tutorial-header-divider"/>
    <span className="tutorial-header-label"><BookOpen size={13}/>{label}</span>
    <WindowDragRegion/><WindowControls/>
  </header>
}

export function AssetTutorial({kind,open,onClose}:{kind:Exclude<Kind,'app'>;open:boolean;onClose:()=>void}){
  const title=useRef<HTMLHeadingElement>(null)
  const sticker=kind==='stickers',favorite=kind==='favorites',name=sticker?'表情包':favorite?'收藏':'朋友圈'
  const steps=favorite?[
    ['微信里打开“收藏”','打开要保存的收藏。图片点开原图，文件先下载，语音先完整播放。'],
    ['点“刷新资源快照”','回到 Moect 的收藏页面点它，更新收藏列表和语音数据。'],
    ['选好收藏，再导出','可按类型、日期或关键词筛选。导出后用 HTML 浏览，Markdown 可放入笔记软件。'],
  ]:sticker?[
    ['微信里打开分类','在电脑微信打开“收藏”或想导出的表情专辑，等表情加载出来。'],
    ['点“刷新资源快照”','回到 Moect 点右上角这个按钮，更新表情分类和数量。'],
    ['勾选分类，再导出','选好分类，点“导出所选分类”。缺少资源时，可先点“缓存所选表情资源”。'],
  ]:[
    ['在电脑微信浏览朋友圈','慢慢翻到目标日期，等图片加载。这样可能缓存高清图，不一定要逐张点开。翻太快可能只有缩略图。'],
    ['点“刷新资源快照”','回到 Moect 点右上角这个按钮，更新朋友圈内容列表。'],
    ['检查预览，再导出','选好账号和日期后默认全选。想只导出几条，可以取消全选，再跨页勾选。'],
  ]
  const finish=()=>{
    onClose()
    requestAnimationFrame(()=>{
      const target=document.getElementById(kind+'-refresh-resources')
      if(!target)return
      target.classList.remove('asset-tutorial-target');void target.offsetWidth;target.classList.add('asset-tutorial-target')
      setTimeout(()=>target.classList.remove('asset-tutorial-target'),2800)
    })
  }
  return <Dialog.Root open={open} onOpenChange={next=>{if(!next)onClose()}}><Dialog.Portal><Dialog.Content ref={prepareTutorial} className="asset-tutorial" aria-describedby="asset-tutorial-description" onPointerDownOutside={event=>event.preventDefault()} onInteractOutside={event=>event.preventDefault()} onOpenAutoFocus={event=>{event.preventDefault();title.current?.focus({preventScroll:true})}}>
    <TutorialTopBar label={name+' · 新手教程'}/>
    <main className="tutorial-main"><div className="tutorial-hero"><Dialog.Title ref={title} tabIndex={-1}>{name}怎么导出？</Dialog.Title><Dialog.Description id="asset-tutorial-description">{sticker?'微信打开分类 → Moect 刷新 → 勾选分类导出。':favorite?'微信打开收藏 → Moect 刷新 → 勾选收藏导出。':'微信打开内容 → Moect 刷新 → 检查预览后导出。'}</Dialog.Description><span className="tutorial-hero-count">01 <i/> 02 <i/> 03</span></div>
      <div className="tutorial-steps">{steps.map(([title,copy],index)=><section className="tutorial-step" key={title}><div className="tutorial-step-number"><span>0{index+1}</span>{index===0?'在微信':index===1?'在 Moect':'保存到电脑'}</div>{index===0?<BrowseIllustration kind={kind}/>:index===1?<RefreshIllustration kind={kind}/>:<ExportIllustration kind={kind}/>}<h2>{title}</h2><p>{copy}</p>{index<2&&<FlowArrow/>}</section>)}</div>
      <ResourceButtonGuide kind={kind}/>
      <div className="tutorial-bottom-note"><CheckCircle2 size={15}/>{sticker?'刷新后仍然少表情？在微信确认对应分类已加载，再试一次。':favorite?'公众号正文需联网读取。失效文章会保留原链接，未下载的附件会标明原因。':'日期只筛选本机已有记录，不会自动加载微信的历史朋友圈。'}</div>
    </main>
    <footer className="tutorial-footer"><span><BookOpen size={14}/>右上角“新手教程”可随时重新打开</span><div><Button variant="ghost" className="rounded-full" onClick={onClose}><X size={14} className="mr-1.5"/>关闭教程</Button><Button className="rounded-full px-6" onClick={finish}>知道了<ArrowRight size={14} className="ml-2"/></Button></div></footer>
  </Dialog.Content></Dialog.Portal></Dialog.Root>
}
