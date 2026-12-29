import {useEffect, useRef, useState, type ReactNode} from 'react'
import {ArrowUpRight, CheckCircle2, FileCheck2, Github, History, Inbox, Package, Palette, Puzzle, RefreshCw, ShieldCheck, Undo2, X} from 'lucide-react'
import {formatBytes} from './formatBytes'
import './publisher-plugins.css'

type Origin = {number?:number|string; releaseUrl?:string; tag?:string}
type Review = Origin & {
  number:number|string; title:string; author:string; token:string; status:'pending'|'rejected'|'published'
  type:'theme'|'runtime'|'other'; error?:string; id:string; version:string; repo:string; commit:string
  license:string; platforms:string; description:string; permissions:string
}
type PackageInfo = {name:string; version:string; size:number; sha256:string}
type Theme = PackageInfo & {id:string; light:string; dark:string; description:string}
type Checked = PackageInfo & {id:string; number:number|string; token:string; revision:number; description:string
  light?:string; dark?:string; licenseText?:string}
type Entry = Theme & {repo:string; commit:string; withdrawn:boolean}
type Official = PackageInfo & {
  id:string; error?:string
  bundledVersion:string; bundledSize:number; bundledSha256:string; filename:string
  canPublish:boolean; canWithdraw:boolean; withdrawn:boolean
}
type RecordItem = Origin & {at:string; action:string; id:string; name:string; version:string; revision?:number; commit?:string; sha256?:string}
type Directory = {
  revision?:number; loaded?:boolean; catalogError?:string; reviewError?:string
  updateError?:string; updateCheckedAt?:string
  reviews?:Review[]; entries?:Entry[]; history?:RecordItem[]; checked?:Checked; officials?:Official[]
}
type Payload = {kind:string; [k:string]:unknown}
type Confirm = {title:string; text:string; detail:string; label:string; payload:Payload; digest?:string}
type Props = {
  state:{plugins?:Directory; setup_error?:string; job?:{kind:string}}
  startupError?:string
  busy:boolean; execute:(payload:Payload)=>void; openLink:(url:string)=>void
}
const repoUrl='https://github.com/mofan6/Moect'
const checksUrl=repoUrl+'/actions/workflows/plugin-submission.yml'
const statuses={pending:'待审核',rejected:'未通过',published:'已通过'}
const tabs=[['reviews','投稿审核',Inbox],['catalog','插件目录',Package],['history','版本记录',History]] as const

function Pill({children}:{children:ReactNode}) {
  return <span className="pp-pill">{children}</span>
}

function SourceLink({repo,commit,open}:{repo:string;commit:string;open:Props['openLink']}) {
  if (!/^[a-z0-9-]+\/[a-z0-9_.-]+$/i.test(repo)||/\/\.{1,2}$/.test(repo)||!/^[\da-f]{40}$/i.test(commit)) return null
  return <button className="pub-text-link" title={repo+' · '+commit} onClick={()=>open('https://github.com/'+repo+'/tree/'+commit)}>
    {repo} · {commit.slice(0,8)}<ArrowUpRight size={13}/>
  </button>
}

function PackageDetails({item}:{item:PackageInfo}) {
  return <details className="pp-more">
    <summary>软件包 · {formatBytes(item.size)} · SHA-256</summary>
    <code>{item.sha256}</code>
  </details>
}

function OriginLinks({item,open}:{item:Origin;open:Props['openLink']}) {
  if (!item.releaseUrl&&typeof item.number!=='number') return null
  return <div className="pp-links">
    {typeof item.number==='number'&&<button className="pub-text-link" onClick={()=>open(repoUrl+'/issues/'+item.number)}>
      Issue #{item.number}<ArrowUpRight size={13}/>
    </button>}
    {item.releaseUrl&&<button className="pub-text-link" title={item.tag||item.releaseUrl} onClick={()=>open(item.releaseUrl!)}>
      发布页{item.tag&&' · '+item.tag}<ArrowUpRight size={13}/>
    </button>}
  </div>
}

function Colors({theme}:{theme:Checked}) {
  if (!theme.light||!theme.dark) return null
  return <div className="pp-swatches">
    <span><i style={{backgroundColor:theme.light}}/>浅色 {theme.light}</span>
    <span><i style={{backgroundColor:theme.dark}}/>深色 {theme.dark}</span>
  </div>
}

function ConfirmDialog({action,submit,cancel}:{action:Confirm; submit:()=>void; cancel:()=>void}) {
  const dialog=useRef<HTMLDialogElement>(null)
  useEffect(()=>{dialog.current?.showModal()},[])
  return <dialog className="pub-modal pp-modal" aria-labelledby="plugin-confirm" ref={dialog}
    onCancel={cancel} onClick={e=>{
      const box=e.currentTarget.getBoundingClientRect()
      if(e.target===e.currentTarget&&(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom))cancel()
    }}>
    <button className="pub-modal-close" aria-label="关闭对话框" onClick={cancel}><X size={18}/></button>
    <span className="pub-modal-symbol"><ShieldCheck size={24}/></span>
    <h2 id="plugin-confirm">{action.title}</h2>
    <p>{action.text}</p>
    <div className="pub-confirm-summary"><strong>{action.detail}</strong>
      {action.digest&&<small>SHA-256 <code>{action.digest}</code></small>}
    </div>
    <div className="pub-modal-actions">
      <button autoFocus className="pub-button secondary" onClick={cancel}>取消</button>
      <button className="pub-button primary" onClick={submit}>{action.label}</button>
    </div>
  </dialog>
}

export function PublisherPlugins({state,busy,execute,openLink,startupError}:Props) {
  const {reviews=[],entries=[],history=[],officials=[],checked,revision=0,loaded,catalogError,reviewError,updateError,updateCheckedAt}=state?.plugins||{}
  const [tab,setTab]=useState<typeof tabs[number][0]>('reviews')
  const [filter,setFilter]=useState<Review['status']>('pending')
  const [selected,select]=useState<Review['number']>()
  const [checkId,setCheckId]=useState('')
  const [issue,setIssue]=useState('')
  const proof=useRef<HTMLDivElement>(null)
  const [confirm,setConfirm]=useState<Confirm>()
  const requested=useRef(false)
  const refresh=()=>execute({kind:'plugins_refresh'})
  useEffect(()=>{
    if (!loaded&&!busy&&!requested.current) {requested.current=true;refresh()}
  },[busy,loaded])
  const waiting=busy&&state.job?.kind==='plugins_refresh'
  const checking=busy&&state.job?.kind==='plugin_updates'
  const locked=busy||!!state?.setup_error
  const filtered=reviews.filter(r=>r.status===filter)
  const review=filtered.find(r=>r.number===selected)||filtered[0]
  const preview=checked&&review&&checked.number===review.number&&checked.token===review.token&&
    checked.revision===revision&&checked.version===review.version&&checked.id===review.id?checked:null
  useEffect(()=>{proof.current?.scrollIntoView({block:'nearest'})},[preview?.sha256])
  const catalog=[...officials,...entries]
  const previous=catalog.find(item=>item.id===review?.id)
  const upgrade=review&&review.status!=='published'&&previous?.version&&previous.version!==review.version
  const runtime=review?.type==='runtime'
  const reviewBlocked=runtime?(!previous||!('bundledVersion' in previous)||!!previous.error):!!catalogError
  function checkUpdates(id='') {
    setCheckId(id)
    execute(id?{kind:'plugin_updates',id}:{kind:'plugin_updates'})
  }
  function updateActions(id:string,failed:boolean) {
    const candidate=reviews.find(r=>r.id===id&&r.status==='pending'&&r.releaseUrl)
    return <>
      {candidate&&<button className="pub-button subtle" onClick={()=>{
        setTab('reviews');setFilter('pending');select(candidate.number)
      }}>审核 v{candidate.version}</button>}
      <button className="pub-button secondary" disabled={busy||failed} onClick={()=>checkUpdates(id)}>
        <RefreshCw size={13} className={checking&&checkId===id?'pub-spin':''}/>检查更新
      </button>
    </>
  }
  function lookup() {
    const number=Number(issue)
    if (!Number.isSafeInteger(number)||number<1||number>2147483647||busy) return
    select(number); setIssue(''); setFilter(reviews.find(r=>r.number===number)?.status||'pending')
    execute({kind:'plugin_lookup',number})
  }
  function moderate(r:Review) {
    const reject=r.status==='pending'
    const subject=r.releaseUrl?'这次升级':'这条投稿'
    setConfirm({
      title:reject?'将'+subject+'标记为未通过？':'重新审核'+subject+'？',
      text:r.releaseUrl?'仅变更本机审核记录，当前上架的插件不受影响。':'只更改发布中心的本机记录，不会关闭或回复 GitHub Issue。',
      detail:typeof r.number==='number'?'#'+r.number+' · '+r.title:r.title+' · v'+r.version, label:reject?'标记未通过':'重新审核',
      payload:{kind:'plugin_decide',number:r.number,token:r.token,decision:reject?'rejected':'pending'}
    })
  }
  function approve(item:Checked) {
    setConfirm({
      title:'审核通过并上架？',
      text:runtime
        ?'请确认已核对源码、运行库、三端兼容性与分发许可。发布中心将复核 GitHub 发布页和插件包，再更新 Cloudflare 签名清单。'
        :'请确认已审查数据安全、三端兼容性与分发许可。发布中心将重新校验本次提交，在 Moect-Plugins 仓库发布此版 ZIP，再更新 Cloudflare 签名目录。',
      detail:item.name+' · v'+item.version+(typeof item.number==='number'?' · #'+item.number:''),
      digest:item.sha256,label:'确认上架',
      payload:{kind:'plugin_publish',number:item.number,token:item.token,sha256:item.sha256,revision:item.revision}
    })
  }
  function changeListing(item:Entry|Official) {
    const isOfficial='bundledVersion' in item
    const action=item.withdrawn?'恢复上架':'下架'
    setConfirm({
      title:'确认'+action+'该插件？', detail:item.name+' · v'+item.version, digest:item.sha256, label:'确认'+action,
      text:item.withdrawn?'核对已审核的 GitHub 附件，恢复当前版本的在线分发。':'停止在客户端分发当前版本。GitHub 发布页和用户已安装的插件都会保留。',
      payload:{kind:(isOfficial?'official_':'plugin_')+(item.withdrawn?'restore':'withdraw'),id:item.id,version:item.version,
        ...(isOfficial?{sha256:item.sha256}:{revision})}
    })
  }
  function publishOfficial(item:Official) {
    setConfirm({
      title:'上架官方插件？',
      text:'下一步请选择 '+item.filename+'。通过校验后，将在 Moect-Plugins 仓库发布此版 ZIP，再更新 Cloudflare 签名清单。',label:'选择插件包',
      detail:item.name+' · v'+item.bundledVersion+' · '+formatBytes(item.bundledSize),digest:item.bundledSha256,
      payload:{kind:'official_publish',id:item.id,version:item.version,sha256:item.sha256}
    })
  }

  return <div className="pub-content-scroll pub-plugins">
    <div className="pub-heading">
      <div><div className="pub-eyebrow">MOECT PLUGINS</div><h1>插件管理</h1></div>
      <div className="pub-actions">
        {tab==='reviews'&&<button className="pub-button secondary" onClick={()=>openLink(checksUrl)}><Github size={15}/>投稿检查<ArrowUpRight size={13}/></button>}
        {tab==='catalog'&&<button className="pub-button secondary" disabled={busy} onClick={()=>checkUpdates()}>
          <RefreshCw size={15} className={checking&&!checkId?'pub-spin':''}/>检查全部更新
        </button>}
        <button className="pub-button primary" disabled={busy} onClick={refresh}><RefreshCw size={15} className={waiting?'pub-spin':''}/>同步投稿与目录</button>
      </div>
    </div>
    <div className="pp-bar">
      <nav aria-label="插件管理视图">
        {tabs.map(([key,label,Icon])=><button key={key} aria-pressed={tab===key} onClick={()=>setTab(key)}>
          <Icon size={15}/>{label}{key==='reviews'&&reviews.some(r=>r.status==='pending')&&<Pill>{reviews.filter(r=>r.status==='pending').length}</Pill>}
        </button>)}
      </nav>
      {tab==='reviews'?<form onSubmit={e=>{e.preventDefault();lookup()}}>
        <span>#</span><input aria-label="投稿编号" placeholder="Issue 编号" inputMode="numeric" maxLength={10} value={issue} onChange={e=>setIssue(e.target.value.replace(/\D/g,''))}/>
        <button className="pub-button subtle" disabled={busy||!Number(issue)||Number(issue)>2147483647}>按编号导入</button>
      </form>:tab==='catalog'&&<span aria-live="polite">
        {checking?'正在检查插件更新…':updateCheckedAt?'最近检查 '+new Date(updateCheckedAt).toLocaleString('zh-CN',{hour12:false}):''}
        {revision>0&&(checking||updateCheckedAt?' · ':'')+'目录修订号 '+revision}
      </span>}
    </div>
    {[reviewError,catalogError,updateError||startupError].map((error,i)=>error&&<div key={i} role="alert" className="pub-alert">{error}</div>)}

    {tab==='reviews'&&<section className="pub-panel pp-review">
      <aside>
        <div className="pp-filters">
          {(Object.keys(statuses) as Review['status'][]).map(s=>
            <button key={s} aria-pressed={filter===s} onClick={()=>{setFilter(s);select(undefined)}}>{statuses[s]}</button>)}
        </div>
        <div className="pp-queue">
          {filtered.map(r=><button key={r.number} onClick={()=>select(r.number)} aria-pressed={r===review}>
            <strong title={r.title}>{r.title.replace(/^\[插件\]\s*/,'')||'未命名投稿'}</strong>
            <small>{r.releaseUrl?'版本升级 · ':''}{typeof r.number==='number'&&'#'+r.number+' · '}@{r.author}{r.version&&' · v'+r.version}</small>
          </button>)}
          {!filtered.length&&<p>{waiting?'同步中…':'暂无'+statuses[filter]+'的投稿'}</p>}
        </div>
      </aside>
      {!review?<div className="pp-placeholder">
        <span><Inbox size={26}/></span>
        <strong>{waiting?'正在获取插件投稿':filter==='pending'?'暂时没有待审核的投稿':'暂无'+statuses[filter]+'的投稿'}</strong>
        <p>同步 GitHub 投稿，或在上方输入 Issue 编号。</p>
        <button className="pub-text-link" onClick={()=>openLink(repoUrl+'/issues/new?template=plugin.yml')}>查看投稿表单<ArrowUpRight size={13}/></button>
      </div>:<article key={review.number}>
        <div className="pp-detail">
          <div className="pp-line">
            <div className="pp-links">
              <Pill>{review.error?'待修正':runtime?'功能插件':review.type==='theme'?'配色主题':'接口评审'}</Pill>
              {(upgrade||review.releaseUrl)&&<Pill>版本升级</Pill>}
            </div>
            <OriginLinks item={review} open={openLink}/>
          </div>
          <h2>{review.title}</h2>
          {review.error&&<p className="pub-alert" role="alert">{review.error}</p>}
          {runtime&&reviewBlocked&&<p className="pub-alert" role="alert">当前插件的上架状态无法确认，请重新同步目录。</p>}
          <dl>
            <dt>{typeof review.number==='number'?'投稿人':'发布人'}</dt><dd>@{review.author}</dd>
            {review.id&&<><dt>插件版本</dt><dd>{review.id} · {upgrade?<>v{previous.version}（{previous.withdrawn?'已下架':'已上架'}） → v{review.version}（{statuses[review.status]}）</>:'v'+review.version}</dd></>}
            {review.repo&&review.commit&&<><dt>源码</dt><dd><SourceLink repo={review.repo} commit={review.commit} open={openLink}/></dd></>}
            {review.license&&<><dt>许可证</dt><dd>{review.license}</dd></>}
            {review.platforms&&<><dt>兼容系统</dt><dd>{review.platforms}</dd></>}
            {review.description&&<><dt>功能说明</dt><dd>{review.description}</dd></>}
            {review.permissions&&<><dt>数据与联网</dt><dd>{review.permissions}</dd></>}
          </dl>
          {review.type==='other'&&!review.error&&<p className="pub-settings-note">这类插件需要单独适配接口。请在 GitHub 核对用途和数据权限。</p>}
          {preview&&review.status==='pending'&&<div className="pp-proof" ref={proof}>
            <strong><CheckCircle2 size={15}/>已校验 · {preview.name} v{preview.version}</strong>
            {preview.description&&<p>{preview.description}</p>}<Colors theme={preview}/>
            {preview.licenseText&&(runtime?<p>{preview.licenseText}</p>:
              <details className="pp-more"><summary>查看许可原文</summary><pre>{preview.licenseText}</pre></details>)}
            <PackageDetails item={preview}/>
          </div>}
        </div>
        {review.status!=='published'&&<footer>
          <button className="pub-button secondary" disabled={busy} onClick={()=>moderate(review)}>
            {review.status==='pending'?'标记未通过':'重新审核'}
          </button>
          {review.status==='pending'&&(review.type==='theme'||runtime&&!!review.releaseUrl)&&!review.error&&
            (preview?<button className="pub-button primary" disabled={locked||reviewBlocked} onClick={()=>approve(preview)}>
              <ShieldCheck size={15}/>审核通过并上架
            </button>:<button className="pub-button primary" disabled={busy||reviewBlocked} onClick={()=>execute({kind:'plugin_review',number:review.number,token:review.token})}>
              <FileCheck2 size={15}/>校验并预览
            </button>)}
        </footer>}
      </article>}
    </section>}

    {tab==='catalog'&&<section className="pub-panel pp-catalog">
      {catalog.map(item=>{
        const official='bundledVersion' in item
        const error=official?item.error:catalogError
        const blocked=locked||!!error
        return <div key={item.id} className="pp-entry" role="group" aria-label={item.name}>
          {official?<span className="pub-history-icon"><Puzzle size={18}/></span>:
            <span className="pub-history-icon" style={{backgroundColor:item.light,color:item.dark}}><Palette size={18}/></span>}
          <div>
            <h3>{item.name}{item.version&&' · v'+item.version} <Pill>{error?'同步失败':!item.version?'暂未上架':item.withdrawn?'已下架':'已上架'}</Pill></h3>
            {official?<p>本机清单 v{item.bundledVersion}</p>:<>
              <p>{item.description}</p>
              <SourceLink repo={item.repo} commit={item.commit} open={openLink}/>
            </>}
            {official&&item.error&&<div className="pub-alert" role="alert">{item.error}</div>}
            {item.version&&<PackageDetails item={item}/>}
          </div>
          <div className="pub-actions">
            {item.version&&!item.withdrawn&&updateActions(item.id,!!error)}
            {(!official||item.canWithdraw||item.withdrawn)&&<button className={'pub-button '+(item.withdrawn?'subtle':'danger')} disabled={blocked}
              onClick={()=>changeListing(item)}>{item.withdrawn?'恢复上架':'下架'}</button>}
            {official&&item.canPublish&&<button className="pub-button primary" disabled={blocked} onClick={()=>publishOfficial(item)}>上架 v{item.bundledVersion}</button>}
          </div>
        </div>
      })}
      {!catalog.length&&<div className="pub-small-empty"><Puzzle size={19}/>尚无插件</div>}
    </section>}

    {tab==='history'&&<section className="pub-panel pp-catalog">
      {history.map((event,i)=><div key={i} className="pp-entry">
        <span className="pub-history-icon"><History size={17}/></span>
        <div>
          <h3>{event.name||event.id}{event.version&&' · v'+event.version} <Pill>{event.action}</Pill></h3>
          <p>{new Date(event.at).toLocaleString('zh-CN',{hour12:false})}
            {event.revision?' · 目录修订号 '+event.revision:''}{event.commit?' · '+event.commit.slice(0,8):''}</p>
          {event.sha256&&<details className="pp-more"><summary>SHA-256</summary><code>{event.sha256}</code></details>}
        </div>
        <OriginLinks item={event} open={openLink}/>
      </div>)}
      {!history.length&&<div className="pub-small-empty"><Undo2 size={20}/>暂无插件操作记录</div>}
    </section>}
    {confirm&&<ConfirmDialog action={confirm} cancel={()=>setConfirm(undefined)} submit={()=>{
      setConfirm(undefined)
      if(!busy)execute(confirm.payload)
    }}/>}
  </div>
}
