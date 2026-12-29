"""Bounded parsing of embedded WeChat recordinfo/dataitem conversations."""
import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from . import WECHAT_TIME_ZONE


def record_directory(packed):
    """Read the record cache directory from PackedInfoData field 9 / field 1."""
    def fields(blob):
        position = 0
        def number():
            nonlocal position
            value = 0
            for shift in range(0, 70, 7):
                byte = blob[position]; position += 1
                value |= (byte & 127) << shift
                if byte < 128:return value
            raise ValueError()
        while position < len(blob):
            tag = number()
            if not tag >> 3:raise ValueError()
            wire = tag & 7
            if wire == 0:number()
            elif wire in (1, 5):position += 8 if wire == 1 else 4
            elif wire == 2:
                size = number();end = position + size
                if end > len(blob):raise ValueError()
                yield tag >> 3, blob[position:end]
                position = end
            else:raise ValueError()
            if position > len(blob):raise ValueError()
    if not isinstance(packed, (bytes, bytearray)) or len(packed) > 4096:return ''
    try:
        outer = dict(fields(packed))
        name = dict(fields(outer.get(9, b''))).get(1, b'').decode('ascii')
        return name if re.fullmatch('[a-fA-F0-9]{16}', name) else ''
    except (IndexError, ValueError, UnicodeError):return ''


def record_element(root):
    """Find the outer record even when nested records use the other spelling."""
    return next((n for n in root.iter() if n.tag in ('recordxml','recorditem')), None)


def forward_items(root):
    """Pick the first container with direct items, never a child record's list."""
    if root is not None:
        for node in root.iter():
            items = node.findall('dataitem')
            if items or node.tag == 'datalist':
                return items
    return []


def build_forward(data,parent,limit=5000,depth=0,budget=None):
    # Delayed import: reader describes a forward without recursively parsing it.
    from .reader import _xml,_txt,location_details
    budget=budget if budget is not None else [limit]
    title=parent.get('extra',{}).get('title') or '转发的聊天记录'
    result={'title':title,'messages':[],'count':0,'truncated':False}
    payload=parent.get('_forward_xml') or ''
    if depth>=6 or budget[0]<=0:
        result.update(truncated=True,notice='嵌套层数或消息数超过本次处理上限，已保留可读取内容。')
        return result
    if not payload or len(payload)>16*1024*1024:
        result['notice']='这条转发没有附带可读取的逐条明细；仅能保留标题和摘要。'
        return result
    root=_xml(payload)
    if root is None:
        result['notice']='转发明细的格式尚不能解析，已保留标题和摘要。'
        return result
    items=forward_items(root)
    result['title']=root.findtext('title') or title
    result['total']=len(items)
    types={1:(1,'text'),2:(3,'image'),3:(34,'voice'),4:(43,'video'),
           5:(49,'link'),6:(48,'location'),7:(49,'link'),8:(49,'file'),
           17:(49,'chatrecord'),19:(49,'miniprogram'),22:(49,'miniprogram'),37:(47,'emoji')}
    cache = parent.get('_forward_cache')
    if not cache and parent.get('_record_directory') and parent.get('create_time'):
        try:
            month = datetime.fromtimestamp(parent['create_time'], WECHAT_TIME_ZONE).strftime('%Y-%m')
            cache = {'directory': parent['_record_directory'], 'index': '', 'month': month}
        except (ValueError, TypeError, OSError, OverflowError):pass
    for index,item in enumerate(items):
        if budget[0]<=0:
            result['truncated']=True;break
        budget[0]-=1
        try:kind_number=int(item.attrib.get('datatype') or item.findtext('datatype') or 0)
        except ValueError:kind_number=0
        base,kind=types.get(kind_number,(0,'other'))
        nested_xml = None
        if kind=='chatrecord':
            # Detach this level before descendant lookups can borrow the child's fields.
            nested=record_element(item)
            if nested is not None:
                nested_xml=ET.tostring(nested,encoding='unicode') if len(nested) else (nested.text or '').strip()
                nested.clear()
        content=_txt(item,'datadesc') or ''
        name=_txt(item,'sourcename') or _txt(item,'displayname') or '转发消息'
        user=_txt(item,'fromusr') or _txt(item,'realchatname') or ''
        stamp=_txt(item,'srcMsgCreateTime') or _txt(item,'createtime')
        time_text=_txt(item,'sourcetime')
        try:
            timestamp=int(stamp)
            if timestamp>10**12:timestamp//=1000
            if not 0<timestamp<253402300800:raise ValueError()
        except (ValueError,TypeError):
            try:timestamp=int(datetime.strptime(time_text,'%Y-%m-%d %H:%M:%S').replace(tzinfo=WECHAT_TIME_ZONE).timestamp())
            except (ValueError,OverflowError):timestamp=int(parent.get('create_time') or 0)
        try:display_time=datetime.fromtimestamp(timestamp,WECHAT_TIME_ZONE).strftime('%Y-%m-%d %H:%M:%S') if timestamp else time_text
        except (ValueError,OSError,OverflowError):timestamp=0;display_time=time_text
        source=ET.tostring(item,encoding='unicode')
        identifier=_txt(item,'fromnewmsgid') or item.attrib.get('dataid') or str(index)
        child={'local_id':0,'server_id':identifier,'shard':parent.get('shard',0),
            'type':base,'raw_type':base,'type_name':'转发消息','kind':kind,
            'create_time':timestamp,'time_str':display_time,'sender':name,'sender_wxid':user,
            'avatar_url':_txt(item,'sourceheadurl'),'is_sender':bool(user) and user==data.wxid,
            'session':parent.get('session',''),'text':content,'extra':{},
            '_resource_source':source,'_media':data._media_hints(_xml(source)),
            '_forward_item':True,'_forward_id':hashlib.sha256((str(identifier)+str(index)).encode()).hexdigest()[:20]}
        if item.attrib.get('dataid'):child['_media']['paths'].append(item.attrib['dataid'])
        if cache:
            prefix = cache['index'] + '_' if cache['index'] else ''
            child['_forward_cache'] = dict(cache, index=prefix + str(index))
        heading=_txt(item,'datatitle') or _txt(item,'title')
        if kind=='text':child['text']=content or heading
        elif kind in ('image','voice','video','emoji'):
            child['text']={'image':'[图片]','voice':'[语音]','video':'[视频]','emoji':'[动画表情]'}[kind]
            if kind=='emoji':child['content']=content if content.lstrip().startswith('<') else source
            if _txt(item,'datafmt').lower() in ('gif','webp') and kind=='image':child['kind']='emoji'
        elif kind=='file':
            digest = (item.findtext('fullmd5') or '').strip().lower()
            if re.fullmatch('[a-f0-9]{32}', digest):child['_forward_md5'] = digest
            child['extra']={'filename':heading or '转发附件','filesize':_txt(item,'datasize')}
            child['text']='[文件] '+child['extra']['filename']
        elif kind=='location':
            child['extra'].update(location_details(item))
            child['text']='[位置] '+(child['extra'].get('title') or content or heading)
        elif kind in ('link','miniprogram'):
            child['extra']={'title':heading or content or '分享卡片','url':_txt(item,'url') or _txt(item,'link'),
                'description':_txt(item,'desc') or content,'source_name':_txt(item,'appname')}
            child['text']=heading or content or '[分享卡片]'
            if kind=='miniprogram':
                child['extra']['miniprogram']={key:_txt(item,tag) for key,tag in
                    (('appid','appid'),('username','username'),('page_path','pagepath'),('icon_url','weappiconurl'))}
        elif kind=='chatrecord':
            if nested_xml is not None:child['_forward_xml']=nested_xml
            child['extra']['title']=heading or content or '转发的聊天记录'
            child['text']='[聊天记录] '+child['extra']['title']
        elif kind=='other':child['text']=content or heading or '[暂不支持的转发消息类型]'
        # Some record variants embed the original appmsg, including replies.
        if not nested_xml and kind!='text' and content.lstrip().startswith(('<msg','<appmsg')) and '<appmsg' in content:
            child['content']=content
            appmsg=_xml(content)
            child.update(data._describe_appmsg(child,{'text':content,'extra':{}},appmsg))
            embedded=data._media_hints(appmsg)
            for key,values in embedded.items():
                child['_media'].setdefault(key,[])
                for value in values:
                    if value not in child['_media'][key]:child['_media'][key].append(value)
        # An embedded appmsg may supply the record payload. Parse each level only once.
        if child['kind']=='chatrecord':
            child['forward']=build_forward(data,child,limit,depth+1,budget)
        result['messages'].append(child)
    result['count']=len(result['messages'])
    if result['truncated']:result['notice']='消息数超过本次处理上限，已保留可读取内容。'
    elif not items:result['notice']='这条转发未附带逐条明细；仅能保留标题和摘要。'
    return result
