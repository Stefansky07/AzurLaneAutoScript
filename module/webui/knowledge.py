"""Knowledge status inside the existing ALAS tools page."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from pywebio.output import put_button, put_error, put_row, put_scope, put_table, put_text, toast, use_scope

from module.knowledge import KnowledgeBase
from module.knowledge.control import UpdateControl

TAIPEI = timezone(timedelta(hours=8))


def local_time(value):
    if not value:
        return '暂无记录'
    return datetime.fromisoformat(value).astimezone(TAIPEI).strftime('%Y-%m-%d %H:%M:%S')


def render(gui):
    gui.init_menu(name='Knowledge')
    gui.set_title('资料库')
    put_text('舰船装备资料库').style('font-size:1.4rem;font-weight:600;margin:1rem 0')
    put_text('每天 09:00 更新装备榜；周日 09:15 核对目录并清理旧数据（台北时间）。')
    put_text('所有账号共享资料，不需要启动模拟器。更新使用本地程序，不调用 GPT。')
    put_scope('knowledge_summary')
    put_scope('knowledge_actions')
    knowledge, control = KnowledgeBase(), UpdateControl()
    previous = [None]

    def refresh(force=False):
        try:
            status, boards, update = knowledge.status(), knowledge.boards(), control.status()
            signature = json.dumps([status,boards,update],ensure_ascii=False,sort_keys=True)
            if not force and signature == previous[0]:
                return
            previous[0] = signature
            request = update['request']
            active = request and request['state'] in ('pending','running')
            with use_scope('knowledge_summary',clear=True):
                sync = status['last_sync'] or {}
                result = {'updated':'已更新','unchanged':'资料无变化','failed':'更新失败'}.get(sync.get('result'),'尚未检查')
                put_table([['更新状态',result],['最近联网检查',local_time(sync.get('attempted_at'))],
                           ['最近成功检查',local_time(sync.get('successful_check_at'))],
                           ['资料条目',status['entries']],['已确认',status['confirmed']],['待确认',status['pending']]])
                if sync.get('error'):
                    put_error(sync['error'])
                put_table([[b['title'],b['image_date'] or '未标注',b['entries']] for b in boards],
                          header=['来源榜单','榜图日期','条目数'])
                if request:
                    label = {'pending':'已提交，等待后台接收（通常15秒内）','running':'正在更新，完成后自动刷新',
                             'success':'手动更新已完成','failed':'手动更新失败，现有资料保留'}[request['state']]
                    put_text(label)
                    if request['error']:
                        put_error(request['error'])
                seen = update['worker_last_seen']
                connected = seen and datetime.now(timezone.utc)-datetime.fromisoformat(seen)<timedelta(minutes=2)
                put_text('更新后台：'+('已连接' if connected else '等待连接；已提交的请求会保留'))
                put_text('待确认项目由程序或 agent 处理，无须你逐条核对。')
            with use_scope('knowledge_actions',clear=True):
                put_row([put_button('正在更新…' if active else '立即更新',onclick=request_update,
                                    disabled=bool(active),color='primary'),
                         put_button('刷新状态',onclick=lambda:refresh(True))],size='auto auto')
        except (sqlite3.Error,ValueError,OSError) as error:
            with use_scope('knowledge_summary',clear=True):
                put_error('资料暂时无法读取：'+str(error))

    def request_update():
        try:
            control.request()
            toast('已提交资料更新请求')
            refresh(True)
        except (sqlite3.Error,OSError) as error:
            toast('提交失败：'+str(error),color='error')

    refresh(True)
    gui.task_handler.add(refresh,2,True)
