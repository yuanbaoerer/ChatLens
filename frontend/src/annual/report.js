export function mountReport(root, api) {
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch])
  const num = n => Number(n).toLocaleString('zh-CN')
  const share = n => n&&n*100/report.total<.05?'＜0.1%':(n*100/report.total).toFixed(1)+'%'
  const pad = n => String(n).padStart(2,'0')
  const date = s => s ? Number(s.slice(5,7))+' 月 '+Number(s.slice(8,10))+' 日' : '—'
  const elapsed = n => n==null?'无样本':n>=60?Math.floor(n/60)+' 分 '+Math.floor(n%60)+' 秒':n+' 秒'
  const offline=api.offline
  const path = {
    html:'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M10 12l-3 3 3 3M14 12l3 3-3 3',
    shuffle:'M3 6h2c6 0 7 12 13 12h3m-3-3 3 3-3 3M3 18h2q3 0 5-4m4-4q2-4 4-4h3m-3-3 3 3-3 3',
    pair:'M16 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2M13.5 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M17 4a4 4 0 0 1 0 7.5M21 21v-2a4 4 0 0 0-3-3.8',
    left:'M20 12H4m7-7-7 7 7 7',right:'M4 12h16m-7-7 7 7-7 7',down:'m6 9 6 6 6-6',
    calendar:'M7 2v4M17 2v4M3 10h18M5 4h14q2 0 2 2v13q0 2-2 2H5q-2 0-2-2V6q0-2 2-2Z',
    lock:'M7 11V7a5 5 0 0 1 10 0v4M6 11h12q2 0 2 2v6q0 2-2 2H6q-2 0-2-2v-6q0-2 2-2Zm6 4v2',
    save:'M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
    chat:'M4 16a9 9 0 1 1 4 4L3 21Z',
    sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2'
  }
  const icon = k => `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${path[k]}"/></svg>`
  const list = (n,fn) => Array.from({length:n},(_,i)=>fn(i)).join('')
  const btn = (action,label,css='',extra='') => `<button type="button" class="${css}" data-do="${action}" ${extra}>${label}</button>`
  const quiet = html => `<p class="note">${html}</p>`
  const metric = (label,value) => `<div class="metric"><small>${label}</small><strong>${value}</strong></div>`
  const tile = (title,html,cls='') => `<section class="tile ${cls}"><h3>${title}</h3>${html}</section>`
  const monthName = i => (i+1)+' 月'
  const days=['一','二','三','四','五','六','日']
  let years=[],friends=[],year,peer,mode='personal',page=0,report,prior,serial=0,busy=false
  let pair=false, selectedDay='', saving=false
  const reduced=matchMedia('(prefers-reduced-motion: reduce)')
  const pool = () => friends.filter(f=>f.years.includes(year))
  const trimmed = name => `<b class="name" title="${esc(name)}">${esc(name)}</b>`
  // Keep the final value as text. Only the individual digit strips move.
  function roll(value){
    return Array.from(num(value),(c,i)=>{
      if(c<'0'||c>'9')return c
      const steps=6+i%4
      const strip=Array.from({length:steps},(_,j)=>(+c+10+j-steps)%10).join('&#10;')
      return `<span class="digit"><span style="--steps:${steps};--i:${i}" data-strip="${strip}">${c}</span></span>`
    }).join('')
  }
  function paint(html) {
    root.innerHTML=html
    root.scrollTop=0
  }
  // Twelve etched arcs, a rising sun and three slowly drifting contour layers.
  function landscape(){
    const dots=list(37,i=>{
      const t=i*Math.PI/36,x=588+Math.cos(t)*178,y=281-Math.sin(t)*178
      return `<circle cx="${x}" cy="${y}" r="${i%3?.95:2.4}" fill="currentColor"/>`
    })
    const ridge=(k,curve)=>`<g class="ridge r${k}"><path d="${curve}V560H-60Z" fill="currentColor" opacity=".1"/>
      ${list(22,i=>`<path d="${curve}" fill="none" transform="translate(0 ${i*5.4})" opacity="${.54-i*.019}" stroke="currentColor" stroke-width=".86"/>`)}</g>`
    return `<svg class="scene" aria-hidden="true" viewBox="0 0 820 480" preserveAspectRatio="xMidYMid slice">
      <defs><linearGradient id="amber" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#ffb565"/><stop offset="1" stop-color="#f9d795" stop-opacity=".23"/></linearGradient></defs>
      <g class="sky">
        <circle cx="588" cy="281" r="204" fill="none" stroke="currentColor" opacity=".12"/>
        <g opacity=".5">${dots}</g>
        ${list(12,i=>`<circle cx="588" cy="281" r="${106+i*5.1}" fill="none" stroke="currentColor" opacity="${.03+i*.011}"/>`)}
        <circle class="sun" cx="588" cy="281" r="93" fill="url(#amber)"/>
        <path d="M521 146q7 0 9-10 1 10 9 10-8 1-9 10-2-9-9-10M675 92q6 0 7-8 1 8 7 8-6 1-7 8-1-7-7-8" fill="currentColor"/>
      </g>
      ${ridge(1,'M-60 390C112 275 182 458 364 360S644 192 880 297')}
      ${ridge(2,'M-60 448C180 304 346 443 550 342S768 226 880 226')}
      ${ridge(3,'M-60 413C132 370 278 414 419 437S731 276 880 338')}
    </svg>`
  }
  function home(){
    busy=false;report=prior=null
    pair=mode==='pair'
    if(!peer?.years.includes(year))peer=null
    api.homeControls({years,year,mode,
      select:value=>{if(year!==value){year=value;home()}},
      selectMode:value=>{if(mode!==value){mode=value;home()}}
    })
    const current=root.querySelector('.home')
    const shell=`<div class="shell home">
      <header><h1>年报</h1><slot name="mode"></slot></header>
      <div class="cover">
        ${current?'':landscape()}
        <div class="intro">
          <div class="kicker">MOECT <i></i> ANNUAL</div>
          <div class="year">${year}</div>
          <h2>${pair?'我们聊过的这一年':'这一年的对话'}</h2>
          <p>${pair?'选一位好友，看看你们的聊天默契。':'从第一条消息，到最热闹的那一天。'}</p>
        </div>
      </div>
      <div class="options">
        <div><slot name="year"></slot></div>
        ${pair?btn('pick',icon('pair')+trimmed(peer?.display||'选择好友')+icon('down'),'pick person','aria-label="选择好友"'):''}
        ${btn('start',(pair?'生成双人年报':'生成个人年报')+icon('right'),'primary start',pair&&!pool().length?'disabled':'')}
      </div>
      <footer>${icon('lock')}${pair&&!pool().length?'这个年份没有可统计的好友私聊，请切换年份。':'仅在本机分析当前快照。隐藏会话和系统消息不计入年报。'}</footer>
    </div>`
    if(!current){paint(shell);return}
    // Keep the landscape and mode switch mounted while editing the selection.
    const next=document.createElement('template')
    next.innerHTML=shell
    for(const sel of ['.intro','.options','footer']){
      current.querySelector(sel).replaceWith(next.content.querySelector(sel))
    }
  }
  const waiting = (title,sub,action) => paint(`<div class="center"><div class="spinner"></div><h2>${title}</h2>${quiet(sub)}${btn(action,'取消','soft')}</div>`)
  function problem(text,action='home'){
    busy=false
    paint(`<div class="center">${icon('calendar')}<h2>${esc(text)}</h2>${btn(action,action==='init'?'重新读取':'返回','soft')}</div>`)
  }
  async function init(){
    const run=++serial
    waiting('正在整理可选年份','仅查询当前归档中的会话和日期','stop')
    try{
      const result=await api.options()
      if(api.signal.aborted||serial!==run)return
      years=result.years;friends=result.friends
      if(!years.length)return problem('当前归档没有可统计的聊天记录','init')
      year=years[0];home()
    }catch(e){if(serial===run&&!api.signal.aborted)problem(e.message,'init')}
  }
  async function generate(friend){
    if(busy)return
    busy=true
    const run=++serial
    const target=friend?'pair':'personal'
    // Keep the originating scene in place on fast local reads.
    root.inert=true
    const pending=setTimeout(()=>{
      if(api.signal.aborted||serial!==run)return
      root.inert=false
      waiting('正在生成'+year+' 年的'+(friend?'双人':'个人')+'年报','在本机统计，较大的归档需要一些时间。','cancel')
    },150)
    try{
      const result=await api.generate({year,mode:target,...(friend?{session:friend.username}:{})})
      if(api.signal.aborted||serial!==run)return
      busy=false
      if(!result.total)return problem('这个年份没有可统计的消息','back')
      report=result;mode=target;pair=!!friend;peer=friend;page=0;selectedDay=''
      draw()
    }catch(e){if(serial===run&&!api.signal.aborted)problem(e.message,'back')}
    finally{clearTimeout(pending);if(serial===run)root.inert=false}
  }
  function back(){
    if(prior){
      report=prior.report;page=prior.page;selectedDay=prior.selectedDay;prior=null;mode='personal';pair=false;peer=null;draw()
    }else home()
  }
  function bars(values,label){
    const peak=values.indexOf(Math.max(...values)),max=values[peak]
    return `<div class="bars">${values.map((v,i)=>btn('bar:'+i,
      `<i style="--n:${v/max};--i:${i}"></i><small>${label(i)}</small>`,
      '',`aria-label="${label(i)}，${num(v)} 条" aria-pressed="${i===peak}"`)).join('')}</div>`
  }
  function showMonth(i){
    const count=report.months[i]
    root.querySelector('.summary').textContent=monthName(i)+'　'+num(count)+' 条，占全年 '+share(count)
    root.querySelectorAll('.bars button').forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)))
  }
  function stats(){
    const d=report
    const m=d.months.indexOf(Math.max(...d.months))
    const heading=pair?'你们聊了 '+num(d.activeDays)+' 天':'这一年，聊了 '+num(d.activeDays)+' 天'
    return `<section class="lead">${landscape()}<div><h2>${heading}</h2>
      <p class="total"><strong class="big" aria-label="${num(d.total)}">${roll(d.total)}</strong> 条消息</p>
      <div class="facts">${metric('我发出',num(d.sent))}${metric(pair?'对方发出':'我收到',num(d.received))}
      ${d.unknown?metric('方向未知',num(d.unknown)):''}${pair?metric('双向聊天',d.pair.mutualDays+' 天'):metric('好友 · 群聊',d.friends+' · '+d.groups)}</div></div></section>
      ${tile('每月消息量',`<div class="summary" aria-live="polite">${monthName(m)}最热闹，共 ${num(d.months[m])} 条</div>${bars(d.months,monthName)}`)}
      <div class="dates"><span>年内首次　${esc(d.first)}</span><span>年内最后　${esc(d.last)}</span></div>
      ${d.retained?quiet('含 '+num(d.retained)+' 个未识别联系人的本地会话，单独计入总量。'):''}`
  }
  function cell(v,max,label){
    const title=label+' · '+num(v)+' 条'
    const style=`--level:${v?Math.round(19+81*Math.sqrt(v/max)):5}%`
    if(v&&label.includes('-'))return btn('date:'+label,'','cell',
      `aria-label="${title}" title="${title}" style="${style}" aria-pressed="${label===selectedDay}" tabindex="${label===selectedDay?0:-1}"`)
    return `<i class="cell" title="${title}" style="${style}"></i>`
  }
  function dayDetails(){
    const count=report.days[selectedDay]
    const weekday=days[(new Date(selectedDay).getUTCDay()+6)%7]
    const peak=selectedDay===report.peak.date
    return `<div class="day-fact"><small>${peak?'消息最多的一天':'那天是星期'+weekday}</small><h2>${date(selectedDay)}</h2>
      ${quiet(num(count)+' 条消息，占全年 '+share(count))}</div>`
  }
  function selectDay(day,focus=false){
    if(!report.days[day])return
    selectedDay=day
    const current=root.querySelector('.calendar [aria-pressed="true"]')
    current.setAttribute('aria-pressed','false');current.tabIndex=-1
    const next=root.querySelector(`[data-do="date:${day}"]`)
    next.setAttribute('aria-pressed','true');next.tabIndex=0
    if(focus)next.focus({preventScroll:true})
    root.querySelector('.day-fact').outerHTML=dayDetails()
  }
  function calendar(){
    const d=report,n=new Date(Date.UTC(year,1,29)).getUTCMonth()===1?366:365
    if(!d.days[selectedDay])selectedDay=d.peak.date
    const offset=(new Date(Date.UTC(year,0,1)).getUTCDay()+6)%7
    const count=Math.ceil((n+offset)/7)
    const start=Date.UTC(year,0,1)
    const grid=list(n,i=>{
      const day=new Date(start+i*86400000).toISOString().slice(0,10)
      return cell(d.days[day]||0,d.peak.count,day)
    })
    const moment=dayDetails()+`<div class="day-tools">
      ${d.activeDays>1?btn('shuffle',icon('shuffle')+'随机一天','mini'):''}
      ${pair&&!offline?btn('dayPreview',icon('chat')+'看当天会话','mini'):''}</div>`
    const top=d.weekdays.indexOf(Math.max(...d.weekdays))
    return `<div class="opening"><h2>最长连续 ${d.streak.days} 天</h2>${quiet(d.streak.days===1?'全年有 '+d.activeDays+' 个活跃日。':date(d.streak.start)+' 至 '+date(d.streak.end)+'，每天都有消息。')}</div>
      ${tile('全年聊天日历',`<div class="labels">${list(12,i=>`<span>${monthName(i)}</span>`)}</div>
      <div class="calendar" role="group" aria-label="选择有消息的日期" style="--weeks:${count}">${list(offset,()=>'<i></i>')}${grid}</div>
      <div class="legend"><span>选择有消息的日期查看详情</span>少 ${[0,1,3,6,10].map(v=>cell(v,10,'色阶')).join('')} 多</div>`)}
      <div class="duo"><section class="tile date-card">${moment}</section>
      ${tile('最活跃的星期',`<h2>星期${days[top]}</h2>${quiet('全年累计 '+num(d.weekdays[top])+' 条消息')}`)}</div>`
  }
  function rhythm(){
    const d=report,max=Math.max(...d.heatmap.flat(),1),h=d.hours.indexOf(Math.max(...d.hours))
    return `<div class="opening"><h2>${pad(h)} 点的消息最多</h2>${quiet('一年里，凌晨 0 点到 6 点共收发 '+num(d.night)+' 条消息。')}</div>
      ${tile('一周里的 24 小时',`<div class="heat"><span></span>${list(24,i=>`<small>${i%3?'':pad(i)}</small>`)}
      ${list(7,i=>`<small>周${days[i]}</small>`+list(24,j=>cell(d.heatmap[i][j],max,'周'+days[i]+' '+pad(j)+':00')))}</div>
      ${quiet('按北京时间统计，颜色越深，消息越多。')}`)}
      ${pair?`<div class="duo">${d.pair.hours.map((hours,i)=>tile(i?'对方常聊时段':'我的常聊时段',`<strong>${hours.some(Boolean)?pad(hours.indexOf(Math.max(...hours)))+' 点':'暂无记录'}</strong>`)).join('')}</div>`:''}`
  }

  function leaders(title,rows,group){
    return tile(title,rows.length?rows.map((r,i)=>`<div class="rank" style="--i:${i}">
      <small>${pad(i+1)}</small><span>${trimmed(r.name)}<small>${num(r.count)} 条 · ${r.days} 天</small></span>
      ${offline?'':btn((group?'group:':'friend:')+i,icon('chat'),'round','title="预览会话" aria-label="预览会话"')}
      ${group||offline?'':btn('dual:'+i,'双人年报','mini')}
    </div>`).join(''):quiet('这一年没有相关记录'))
  }
  function company(){
    return `<div class="opening"><h2>常常说话的人</h2>${quiet('按全年消息总数排序，群聊包含所有成员的消息。')}</div>
      <div class="duo">${leaders('好友',report.topFriends,false)}${leaders('群聊',report.topGroups,true)}</div>`
  }
  function ties(){
    const {longest,mutual,streak,quieter}=report.bonds
    const result=(title,info,description)=>tile(title,info?`<h2>${trimmed(info.name)}</h2>${quiet(description)}`:quiet('没有符合条件的记录'))
    return `<div class="opening"><h2>一年里的陪伴</h2>${quiet('把私聊按天来数，看看哪些名字经常出现。')}</div>
      <div class="duo">
        ${result('聊天的天数最多',longest,'共 '+longest?.days+' 天有聊天记录')}
        ${result('有来有回的日子最多',mutual,'有 '+mutual?.days+' 天你们都发过消息')}
        ${result('连续聊天最久',streak,'连续 '+streak?.days+' 天有消息')}
        ${quieter?result('下半年消息降幅最大',quieter,'上半年 '+num(quieter.before)+' 条，下半年 '+num(quieter.after)+' 条'):tile('上下半年对比',quiet('仅统计已结束的年份，需要有下半年消息数减少的好友。'))}
      </div>${quiet('统计以现有记录为准，记录缺失也会影响天数和前后变化。')}`
  }
  function closest(){
    return `<div class="opening"><h2>每个月，和谁聊得最多？</h2>${quiet(offline?'按每月的私聊消息数统计。':'选择有记录的月份，打开与当月常聊好友的双人年报。')}</div>
      <div class="wall">${report.monthlyFriends.map((r,i)=>{
        const content=`<small>${monthName(i)}</small>${r?trimmed(r.name)+`<span>${num(r.count)} 条</span>`:'<span>—</span>'}`
        return offline||!r?`<div>${content}</div>`:btn('month:'+i,content)
      }).join('')}</div>
      <div class="duo">${report.fastFriends.map((r,i)=>tile(i?'回我最快的好友':'我回复最快的好友',r?`<div class="inline">${trimmed(r.name)}<strong>${elapsed(r.seconds)}</strong></div>`:quiet('可统计的对话不足'))).join('')}</div>
      ${quiet('按双方交替发言的间隔中位数比较，仅含 30 分钟内的回复，每个方向至少 5 次。')}`
  }
  function exchange(){
    const d=report,p=d.pair
    const match=(label,a,b)=>`<div class="comparison"><b>${a}</b><small>${label}</small><b>${b}</b></div>`
    return `<div class="opening"><h2>有 ${p.mutualDays} 天，你们有来有回</h2>${quiet('年内第一条聊天记录在 '+d.first+'，最后一条在 '+d.last+'。')}</div>
      ${tile('对话的两端',`<div class="names"><b>我</b>${trimmed(peer.display)}</div>
      ${match('发出的消息',num(d.sent)+' 条',num(d.received)+' 条')}
      ${match('发出的字数',num(p.characters[0]),num(p.characters[1]))}
      ${match('主动开口',p.initiated[0]+' 天',p.initiated[1]+' 天')}
      ${match('回复用时中位数',elapsed(p.replySeconds[0]),elapsed(p.replySeconds[1]))}
      ${quiet('每天第一条消息计为主动开口。回复用时仅统计 30 分钟内双方交替发言的间隔。')}`)}
      ${offline?'':`<div class="actions">${btn('preview',icon('chat')+'预览会话','soft')}${btn('export',icon('save')+'导出这一年的会话','soft')}</div>`}`
  }
  function clouds(items,emoji=false){
    if(!items.length)return quiet('没有匹配到'+(pair?'共同使用的':'常用的')+(emoji?'表情':'词语'))
    return `<div class="cloud">${items.map((row,i)=>`<span style="--i:${i};--weight:${Math.sqrt(row.count/items[0].count)}">${esc(row.word)}<small>×${num(row.count)}</small></span>`).join('')}</div>`
  }
  function language(){
    const d=report
    return `<div class="opening"><h2>${pair?'我们共同的口头禅':'常挂在嘴边的话'}</h2>${quiet((pair?'下方为双方都用过的表达，次数相加。':'仅统计自己发送的内容。')+'匹配本地词表和文本表情，不展示聊天原文。')}</div>
      ${tile(pair?'常用词交集':'常用词',clouds(d.words))}${tile('常用表情',clouds(d.emojis,true))}
      ${pair?'<div class="duo">'+d.pair.words.map((words,i)=>tile(i?'对方常说':'我常说',clouds(words.slice(0,3))+clouds(d.pair.emojis[i].slice(0,2),true))).join('')+'</div>':''}`
  }
  const posterHint = () => pair ? '海报画面只保留年份和统计数字，文件名包含对方的显示名。' : '海报只保留年份和统计数字，不包含姓名、头像和聊天内容。'
  function archive(){
    const d=report
    return `<div class="opening"><h2>不止是文字</h2>${quiet('全年收发文字和引用回复共 '+num(d.characters)+' 字。')}</div>
      ${tile('消息类型',d.types.map(({label,count},i)=>`<div class="kind">
      <span>${esc(label)}</span><div><i style="--i:${i};width:${count/d.types[0].count*100}%"></i></div>
      <b>${num(count)}</b><small>${share(count)}</small></div>`).join(''))}
      <div class="actions">${btn('save',icon('save')+(pair?'保存统计海报':'保存匿名海报'),'primary')}</div>
      ${quiet(posterHint())}`
  }
  // A personal closing page, derived only from the selected year's counts.
  function keepsake(){
    const d=report,h=d.hours.indexOf(Math.max(...d.hours))
    const names=pair?['深夜电台','日出搭档','早安搭子','午间碰头','午后茶友','黄昏同路人','晚间放映室','睡前加时赛']:['夜航员','追光的人','早间播报员','午间来信','午后茶客','日落收藏家','晚间放映员','月光常客']
    const name=names[h<5?0:h<7?1:h<11?2:h<14?3:h<17?4:h<19?5:h<22?6:7]
    const maximum=Math.max(...d.months)
    const stars=d.months.map((n,i)=>{
      const angle=(i-2)*Math.PI/6, r=82+60*Math.sqrt(n/maximum)
      return [174+Math.cos(angle)*r,174+Math.sin(angle)*r]
    })
    const constellation=`<svg viewBox="0 0 348 348" aria-hidden="true" class="constellation">
      ${[82,112,142].map(r=>`<circle cx="174" cy="174" r="${r}" fill="none" stroke="currentColor" stroke-dasharray="2 5" opacity=".27"/>`).join('')}
      <polygon points="${stars.join(' ')}" fill="currentColor" fill-opacity=".07" stroke="currentColor" stroke-opacity=".64" pathLength="1"/>
      ${stars.map(([x,y],i)=>`<g style="--i:${i}">
        <circle cx="${x}" cy="${y}" r="${d.months[i]?5:2}" fill="currentColor"/>
        <text x="${x+(x-174)*.15}" y="${y+(y-174)*.15+4}" text-anchor="middle" fill="currentColor" font-size="11">${pad(i+1)}</text>
      </g>`).join('')}
      <g class="orbit"><path d="M174 121 Q177 171 227 174 Q177 177 174 227 Q171 177 121 174 Q171 171 174 121Z" fill="currentColor"/></g>
    </svg>`
    return `<section class="keepsake">
      <div><div class="kicker">MOECT <i></i> ${year}</div>
        <p>${pair?'你们的':'你的'}年度聊天印记</p><h2>${name}</h2>
        <p>${pad(h)}:00 到 ${pad(h)}:59，一共 ${num(d.hours[h])} 条消息。<br>这一年，${pair?'你们':'你'}在这个时段最活跃。</p>
        <small>${date(d.peak.date)}格外热闹，一天聊了 ${num(d.peak.count)} 条。</small>
      </div>${constellation}
    </section>
    ${quiet('十二个点对应一到十二月。离中心越远，那个月的消息就越多。')}`
  }
  function chapters(){
    return [['总览',stats],['日历',calendar],['作息',rhythm],...(pair?[['默契',exchange]]:[['常聊',company],['陪伴',ties],['每月',closest]]),['词语',language],['构成',archive],['印记',keepsake]]
  }
  function draw(){
    paint(`<div class="shell story">
      <header>${offline?'<b class="brand">MOECT</b>':btn('back',icon('left'),'round','aria-label="返回"')}
        <div class="who">${year} · ${pair?'和 '+esc(peer.display)+' 的双人年报':'个人年报'}</div>
        ${btn('save',icon('save')+'保存海报','soft','title="'+posterHint()+'"')}
        ${offline?'':btn('html',icon('html')+'导出 HTML','primary','title="导出离线年报，包含显示名和统计数据，不含聊天原文"')}
      </header>
      ${offline&&report.partialShards?quiet(num(report.partialShards)+' 个消息库未能读取，下方统计只包含可读取的记录。'):''}
      <nav aria-label="年报章节">${chapters().map(([title],i)=>btn('page:'+i,title)).join('')}</nav>
      <div class="stage"><article tabindex="0"></article></div>
      <div class="pager"><small></small>
        <div class="track"><i></i></div>
        ${btn('prev',icon('left'),'round','aria-label="上一章"')}
        ${btn('next','','primary')}
      </div>
    </div>`)
    showPage(0)
  }
  function showPage(dir){
    const pages=chapters(),[title,render]=pages[page]
    const article=root.querySelector('article')
    const nav=root.querySelector('nav')
    const last=page===pages.length-1
    Array.from(nav.children).forEach((el,index)=>{
      el.classList.toggle('active',index===page)
      el.setAttribute('aria-current',index===page?'page':'false')
    })
    const active=nav.children[page]
    if(active.offsetLeft<nav.scrollLeft||active.offsetLeft+active.offsetWidth>nav.scrollLeft+nav.clientWidth){
      nav.scrollTo({left:active.offsetLeft-(nav.clientWidth-active.clientWidth)/2,behavior:reduced.matches?'instant':'smooth'})
    }
    root.querySelector('.pager small').textContent=pad(page+1)+'　/　'+pad(pages.length)
    root.querySelector('.track i').style.transform='scaleX('+((page+1)/pages.length)+')'
    root.querySelector('[data-do="prev"]').disabled=page===0
    root.querySelector('[data-do="next"]').innerHTML=last?'再看一遍'+icon('left'):'下一章'+icon('right')
    article.setAttribute('aria-label',title)
    article.innerHTML=render()
    article.scrollTop=0
    for(const anim of article.getAnimations())anim.cancel()
    if(!reduced.matches)article.animate([
      {opacity:.15,transform:dir?'translateX('+dir*24+'px)':'translateY(9px)'},
      {opacity:1,transform:'translate(0)'}
    ],{duration:dir?480:580,easing:'cubic-bezier(.22,1,.36,1)'})
    if(dir)article.focus({preventScroll:true})
    for(const b of root.querySelectorAll('[data-do=save],[data-do=html]'))b.disabled=saving
  }
  function turn(to){
    if(to===page||to<0||to>=chapters().length)return
    const direction=Math.sign(to-page)
    page=to
    showPage(direction)
  }
  function poster(){
    const d=report,canvas=document.createElement('canvas')
    canvas.width=1080;canvas.height=1440
    const c=canvas.getContext('2d')
    c.fillStyle='#f4f6ef';c.fillRect(0,0,1080,1440)
    const ink='#183f35',sage='#51806e'
    function type(text,x,y,px,color=ink,bold=500){
      c.fillStyle=color;c.font=bold+' '+px+'px "WCE HarmonyOS Sans","Microsoft YaHei",sans-serif'
      c.fillText(text,x,y)
    }
    type('MOECT    /    ANNUAL',80,100,30,sage)
    type(String(d.year),70,340,222,ink,600)
    type(pair?'我们的双人年报':'我的聊天年报',80,435,60)
    const sun=c.createLinearGradient(0,195,0,465)
    sun.addColorStop(0,'#ed965e');sun.addColorStop(1,'#ffe9bc')
    c.fillStyle=sun;c.beginPath();c.arc(830,330,144,0,Math.PI*2);c.fill()
    for(let i=0;i<34;i++){
      c.beginPath();c.moveTo(0,525+i*4);c.bezierCurveTo(430,730+i*3,810,255+i*6,1080,439+i*6)
      c.strokeStyle='rgba(43,110,87,'+(.72-i*.016)+')';c.lineWidth=1.6;c.stroke()
    }
    type(num(d.total),80,825,106)
    type('收发消息',82,890,33,sage)
    ;[[d.activeDays,'活跃天数'],[d.streak.days,'连续聊天天数'],[d.peak.count,'单日消息峰值']].forEach(([number,label],i)=>{
      type(num(number),80+320*i,1030,54)
      type(label,80+320*i,1087,29,sage)
    })
    const peak=Math.max(...d.months,1)
    d.months.forEach((count,i)=>{
      const h=Math.max(4,count/peak*140)
      c.fillStyle=count===peak?'#dc8b54':sage;c.fillRect(80+i*78,1303-h,51,h)
      type(pad(i+1),85+i*78,1353,25,sage)
    })
    return canvas.toDataURL('image/png')
  }
  function choose(run=false){
    api.pick(pool(),year,id=>{
      peer=friends.find(f=>f.username===id)
      if(peer&&run)generate(peer)
      else home()
    })
  }
  root.addEventListener('keydown',e=>{
    if(!report||busy||!root.querySelector('article')||e.altKey||e.ctrlKey||e.metaKey)return
    if(e.target.matches('.cell')&&['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key)){
      e.preventDefault()
      const active=Object.keys(report.days).sort()
      selectDay(active[active.indexOf(selectedDay)+(['ArrowUp','ArrowLeft'].includes(e.key)?-1:1)],true)
      return
    }
    if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
      e.preventDefault();turn(page+(e.key==='ArrowLeft'?-1:1))
    }
  })
  let swipe
  root.addEventListener('touchstart',e=>{
    swipe=e.touches.length===1&&e.target.closest('article')?e.touches[0]:null
  },{passive:true})
  root.addEventListener('touchend',e=>{
    if(!swipe||!report||busy)return
    const end=e.changedTouches[0],dx=end.clientX-swipe.clientX,dy=end.clientY-swipe.clientY
    swipe=null
    if(Math.abs(dx)>55&&Math.abs(dx)>Math.abs(dy)*1.8)turn(page-Math.sign(dx))
  },{passive:true})
  root.addEventListener('click',async e=>{
    const button=e.target.closest('button')
    if(!button?.dataset.do||button.disabled)return
    const [action,arg]=button.dataset.do.split(':'),i=Number(arg)
    switch(action){
      case 'pick':choose();break
      case 'start':if(pair&&!peer)choose(true);else generate(pair?peer:null);break
      case 'stop':++serial;api.cancel();problem('已停止读取年份','init');break
      case 'init':init();break
      case 'cancel':++serial;api.cancel();busy=false;back();break
      case 'back':back();break
      case 'home':home();break
      case 'prev':turn(page-1);break
      case 'next':turn((page+1)%chapters().length);break
      case 'page':turn(i);break
      case 'month':case 'dual':{
        const item=action==='month'?report.monthlyFriends[i]:report.topFriends[i]
        const friend=friends.find(f=>f.username===item.username)
        if(!friend){api.error('快照已变化，请重新生成年报');break}
        prior={report,page,selectedDay};generate(friend);break
      }
      case 'friend':case 'group':api.preview((action==='friend'?report.topFriends:report.topGroups)[i].username,year);break
      case 'preview':api.preview(peer.username,year);break
      case 'dayPreview':api.preview(peer.username,year,selectedDay);break
      case 'bar':showMonth(i);break
      case 'date':selectDay(arg);break
      case 'shuffle':{
        const choices=Object.keys(report.days).filter(day=>day!==selectedDay)
        selectDay(choices[Math.floor(Math.random()*choices.length)])
        break
      }
      case 'export':api.exportYear(peer.username,year);break
      case 'save':case 'html':{
        if(saving)return
        saving=true
        const lock=state=>root.querySelectorAll('[data-do=save],[data-do=html]').forEach(b=>b.disabled=state)
        lock(true)
        try{
          if(offline){
            const link=document.createElement('a')
            link.href=poster();link.download=offline.fileStem+'.png';link.click()
          }else{
            await api.save({reportId:report.reportId,...(action==='save'?{png:poster()}:{})})
          }
        }catch(e){if(!api.signal.aborted)api.error?.(e.message||'年报保存失败')}
        finally{saving=false;lock(false)}
        break
      }
    }
  })
  if(offline){
    report=offline.report
    year=report.year;mode=report.mode;pair=mode==='pair'
    peer={display:offline.display}
    draw()
    return
  }
  init()
}
