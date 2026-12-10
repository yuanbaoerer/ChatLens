import {type KeyboardEvent as ReactKeyboardEvent,useEffect,useId,useLayoutEffect,useMemo,useRef,useState} from 'react'
import {createPortal} from 'react-dom'
import {Check,ChevronDown,Search,X} from 'lucide-react'
import {cn} from '@/lib/utils'

export interface SearchableOption<T extends string=string>{
  value:T
  label:string
  meta?:string
  keywords?:string
}

export function SearchableSelect<T extends string=string>({
  value,
  onChange,
  options,
  placeholder='请选择',
  searchPlaceholder='输入关键词搜索…',
  emptyText='无匹配项',
  headerNote,
  disabled=false,
  ariaLabel,
  align='start',
  fullWidth=false,
  triggerClassName,
  menuClassName,
}:{
  value:T
  onChange:(value:T)=>void
  options:SearchableOption<T>[]
  placeholder?:string
  searchPlaceholder?:string
  emptyText?:string
  headerNote?:string
  disabled?:boolean
  ariaLabel?:string
  align?:'start'|'end'
  fullWidth?:boolean
  triggerClassName?:string
  menuClassName?:string
}){
  const [open,setOpen]=useState(false)
  const [query,setQuery]=useState('')
  const [activeIndex,setActiveIndex]=useState(-1)
  const [pos,setPos]=useState<{top:number;left:number;width:number;maxHeight:number}|null>(null)
  const triggerRef=useRef<HTMLButtonElement|null>(null)
  const menuRef=useRef<HTMLDivElement|null>(null)
  const inputRef=useRef<HTMLInputElement|null>(null)
  const listId=useId()
  const optionsId=`${listId}-options`

  const current=options.find(item=>item.value===value)

  const filtered=useMemo(()=>{
    const needle=query.trim().toLowerCase()
    if(!needle)return options
    return options.filter(item=>{
      const hay=`${item.label}\n${item.value}\n${item.meta||''}\n${item.keywords||''}`.toLowerCase()
      return hay.includes(needle)
    })
  },[options,query])

  useEffect(()=>{
    if(!open){setActiveIndex(-1);return}
    const selectedIndex=filtered.findIndex(item=>item.value===value)
    setActiveIndex(filtered.length>0?Math.max(selectedIndex,0):-1)
  },[open])

  useEffect(()=>{
    if(!open)return
    setActiveIndex(current=>{
      if(filtered.length===0)return -1
      return Math.min(Math.max(current,0),filtered.length-1)
    })
  },[open,filtered.length])

  useEffect(()=>{
    if(!open||activeIndex<0)return
    document.getElementById(`${optionsId}-option-${activeIndex}`)?.scrollIntoView?.({block:'nearest'})
  },[open,activeIndex,optionsId])

  const selectOption=(option:SearchableOption<T>)=>{
    onChange(option.value)
    setOpen(false)
    triggerRef.current?.focus()
  }

  const handleInputKeyDown=(event:ReactKeyboardEvent<HTMLInputElement>)=>{
    if(filtered.length===0)return
    if(event.key==='ArrowDown'){
      event.preventDefault()
      setActiveIndex(current=>Math.min(current+1,filtered.length-1))
    }else if(event.key==='ArrowUp'){
      event.preventDefault()
      setActiveIndex(current=>Math.max(current-1,0))
    }else if(event.key==='Home'){
      event.preventDefault()
      setActiveIndex(0)
    }else if(event.key==='End'){
      event.preventDefault()
      setActiveIndex(filtered.length-1)
    }else if(event.key==='Enter'){
      const item=filtered[activeIndex]
      if(!item)return
      event.preventDefault()
      selectOption(item)
    }
  }

  const updatePosition=()=>{
    const trigger=triggerRef.current
    if(!trigger)return
    const rect=trigger.getBoundingClientRect()
    const viewportW=window.innerWidth
    const viewportH=window.innerHeight
    const desiredWidth=Math.min(
      Math.max(rect.width,fullWidth?rect.width:250),
      Math.min(380,viewportW-16),
    )
    let left=align==='end'?rect.right-desiredWidth:rect.left
    left=Math.max(8,Math.min(left,viewportW-desiredWidth-8))

    const spaceBelow=viewportH-rect.bottom-12
    const spaceAbove=rect.top-12
    const openUp=spaceBelow<220&&spaceAbove>spaceBelow
    const maxHeight=Math.max(160,Math.min(340,openUp?spaceAbove:spaceBelow))
    const estimatedHeight=Math.min(maxHeight,320)
    const top=openUp
      ? Math.max(8,rect.top-estimatedHeight-6)
      : Math.min(viewportH-maxHeight-8,rect.bottom+6)

    setPos({top,left,width:desiredWidth,maxHeight})
  }

  useLayoutEffect(()=>{
    if(!open)return
    updatePosition()
    const raf=window.requestAnimationFrame(()=>inputRef.current?.focus())
    const handleResize=()=>updatePosition()
    const handleScroll=(event:Event)=>{
      if(event.target instanceof Node&&menuRef.current?.contains(event.target))return
      setOpen(false)
    }
    window.addEventListener('resize',handleResize)
    window.addEventListener('scroll',handleScroll,true)
    return()=>{
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize',handleResize)
      window.removeEventListener('scroll',handleScroll,true)
    }
  },[open,align,fullWidth])

  useEffect(()=>{
    if(!open){
      setQuery('')
      setPos(null)
      return
    }
    const handlePointer=(event:PointerEvent)=>{
      const target=event.target
      if(!(target instanceof Node))return
      if(triggerRef.current?.contains(target))return
      if(menuRef.current?.contains(target))return
      setOpen(false)
    }
    const handleKey=(event:KeyboardEvent)=>{
      if(event.key==='Escape'){
        event.stopPropagation()
        setOpen(false)
        triggerRef.current?.focus()
      }
    }
    const handleFocusIn=(event:FocusEvent)=>{
      const target=event.target
      if(!(target instanceof Node))return
      if(triggerRef.current?.contains(target))return
      if(menuRef.current?.contains(target))return
      setOpen(false)
    }
    document.addEventListener('pointerdown',handlePointer,true)
    document.addEventListener('keydown',handleKey,true)
    document.addEventListener('focusin',handleFocusIn,true)
    return()=>{
      document.removeEventListener('pointerdown',handlePointer,true)
      document.removeEventListener('keydown',handleKey,true)
      document.removeEventListener('focusin',handleFocusIn,true)
    }
  },[open])

  const triggerText=current?.label||placeholder

  return <>
    <button
      ref={triggerRef}
      type="button"
      disabled={disabled}
      aria-haspopup="listbox"
      aria-expanded={open}
      aria-controls={open?optionsId:undefined}
      aria-label={ariaLabel&&current?`${ariaLabel}，${current.label}`:ariaLabel}
      onClick={()=>{if(!disabled)setOpen(prev=>!prev)}}
      className={cn(
        'pill-trigger',
        fullWidth&&'w-full justify-between min-w-0',
        triggerClassName,
      )}
    >
      <span className="truncate min-w-0 text-left">{triggerText}</span>
      <ChevronDown className="pill-trigger-chevron w-3.5 h-3.5"/>
    </button>
    {open&&typeof document!=='undefined'&&createPortal(
      <div
        ref={menuRef}
        id={`${listId}-menu`}
        className={cn(
          'frosted-surface fixed z-[9999] flex flex-col overflow-hidden rounded-[12px] p-1.5 text-foreground shadow-lg',
          menuClassName,
        )}
        style={{
          top:pos?.top??-9999,
          left:pos?.left??-9999,
          width:pos?.width??260,
          maxHeight:pos?.maxHeight??320,
          ['--frosted-density' as string]:'88%',
          ['--frosted-blur' as string]:'10px',
        }}
      >
        <div className="flex items-center gap-1.5 rounded-lg border border-border/80 bg-background/80 px-2.5 h-8 shrink-0">
          <Search className="w-3.5 h-3.5 text-muted-foreground shrink-0"/>
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-expanded={open}
            aria-controls={optionsId}
            aria-autocomplete="list"
            aria-activedescendant={activeIndex>=0?`${optionsId}-option-${activeIndex}`:undefined}
            aria-label={ariaLabel?`${ariaLabel}搜索`:'搜索选项'}
            value={query}
            placeholder={searchPlaceholder}
            onChange={event=>{setQuery(event.target.value);setActiveIndex(0)}}
            onKeyDown={handleInputKeyDown}
            className="w-full min-w-0 bg-transparent text-xs text-foreground placeholder:text-muted-foreground outline-none"
          />
          {query&&<button
            type="button"
            aria-label="清空搜索"
            onClick={()=>{setQuery('');inputRef.current?.focus()}}
            className="text-muted-foreground hover:text-foreground shrink-0"
          >
            <X className="w-3.5 h-3.5"/>
          </button>}
        </div>
        {headerNote&&<div className="px-2 pt-1.5 pb-1 text-[11px] leading-snug text-muted-foreground border-b border-border/60 shrink-0">
          {headerNote}
        </div>}
        <div
          id={optionsId}
          role="listbox"
          aria-label={ariaLabel}
          className="mt-1 min-h-0 flex-1 overflow-y-auto space-y-0.5 pr-0.5"
        >
          {filtered.length===0
            ? <div className="px-2 py-4 text-center text-xs text-muted-foreground">{emptyText}</div>
            : filtered.map((item,index)=>{
              const selected=item.value===value
              const active=index===activeIndex
              return <button
                key={item.value}
                id={`${optionsId}-option-${index}`}
                type="button"
                role="option"
                tabIndex={-1}
                aria-selected={selected}
                onMouseEnter={()=>setActiveIndex(index)}
                onClick={()=>selectOption(item)}
                className={cn(
                  'w-full flex items-center justify-between gap-2 rounded-[7px] px-2 py-1.5 text-left text-[13px] transition-colors outline-none',
                  selected
                    ? 'bg-primary/12 text-foreground font-medium'
                    : active
                      ? 'bg-black/[0.06] dark:bg-white/[0.08] text-foreground'
                      : 'hover:bg-black/[0.06] dark:hover:bg-white/[0.08] text-foreground',
                )}
              >
                <span className="truncate min-w-0">{item.label}</span>
                <span className="flex items-center gap-1.5 shrink-0">
                  {item.meta&&<span className="text-[11px] text-muted-foreground font-normal tabular-nums">{item.meta}</span>}
                  {selected&&<Check className="w-3.5 h-3.5 text-primary"/>}
                </span>
              </button>
            })}
        </div>
      </div>,
      document.body,
    )}
  </>
}
