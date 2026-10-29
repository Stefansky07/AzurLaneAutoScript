"""Knowledge status using the same groups and widgets as ALAS settings."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from pywebio.output import put_button, put_error, put_html, put_row, put_scope, put_text, toast, use_scope
from pywebio.session import run_js

from module.knowledge import KnowledgeBase
from module.knowledge.control import UpdateControl
from module.webui.widgets import get_title_help, put_none, put_output

TAIPEI = timezone(timedelta(hours=8))


def local_time(value):
    if not value:
        return '暂无记录'
    return datetime.fromisoformat(value).astimezone(TAIPEI).strftime('%Y-%m-%d %H:%M:%S')


def field(name, title, value, help_text=None):
    value = str(value)
    put_output(dict(widget_type='state',name='Knowledge_'+name,title=title,
                    value=value,options=[value],help=help_text))


def render(gui):
    gui.init_menu(name='Knowledge')
    gui.set_title('资料库')
    put_scope('_groups',[put_none(),put_scope('groups'),put_scope('navigator')])
    groups = [('KnowledgeUpdate','资料更新','每天 09:00 检查更新，所有账号共用。'),
              ('KnowledgeStats','资料统计','待确认项目由程序或 agent 处理。'),
              ('KnowledgeSources','来源榜单','每周日 09:15 核对来源并清理旧数据。')]
    for ident,title,description in groups:
        put_scope('group_'+ident,scope='groups')
        with use_scope('group_'+ident):
            put_text(title)
            put_text(description)
            put_html('<hr class="hr-group">')
            put_scope(ident+'_fields')
            if ident == 'KnowledgeUpdate':
                put_scope('knowledge_actions')
        # Match the existing setting-page navigator, including its theme styles.
        with use_scope('navigator'):
            script = '''$("#pywebio-scope-groups").scrollTop(
                $("#pywebio-scope-group_%s").position().top
                + $("#pywebio-scope-groups").scrollTop() - 59);''' % ident
            put_button(title,onclick=lambda script=script:run_js(script),color='navigator')

    knowledge, control = KnowledgeBase(), UpdateControl()
    previous = [None]

    def refresh(force=False):
        try:
            status, boards, update = knowledge.status(), knowledge.boards(), control.status()
            request = update['request']
            state = request['state'] if request else None
            active = state in ('pending','running')
            seen = update['worker_last_seen']
            connected = bool(state == 'running' or (seen and
                datetime.now(timezone.utc)-datetime.fromisoformat(seen)<timedelta(minutes=2)))
            signature = json.dumps([status,boards,request,connected],ensure_ascii=False,sort_keys=True)
            if not force and signature == previous[0]:
                return
            previous[0] = signature
            sync = status['last_sync'] or {}
            result = {'updated':'更新完成','unchanged':'已是最新','failed':'更新失败'}.get(sync.get('result'),'尚未检查')
            result = {'pending':'等待更新','running':'正在更新','failed':'更新失败'}.get(state,result)
            with use_scope('KnowledgeUpdate_fields',clear=True):
                field('Status','更新状态',result)
                field('LastCheck','最近检查',local_time(sync.get('attempted_at')))
                field('LastSuccess','最近成功',local_time(sync.get('successful_check_at')))
                field('Worker','更新后台','已连接' if connected else '等待连接')
                error = (request or {}).get('error') or sync.get('error')
                if error:
                    put_error(error)
            with use_scope('KnowledgeStats_fields',clear=True):
                field('Entries','资料条目',status['entries'])
                field('Confirmed','已确认',status['confirmed'])
                field('Pending','待确认',status['pending'])
            with use_scope('KnowledgeSources_fields',clear=True):
                for board in boards:
                    field('Board'+str(board['page_id']),board['title'],str(board['entries'])+' 条',
                          '榜图日期：'+(board['image_date'] or '未标注'))
            with use_scope('knowledge_actions',clear=True):
                put_scope('arg_container-input-KnowledgeActions',[
                    get_title_help(dict(title='手动更新',help='立即检查榜单变化。')),
                    put_row([put_button('更新中' if active else '立即更新',onclick=request_update,
                                        disabled=active,color='on'),None,
                             put_button('刷新',onclick=lambda:refresh(True),color='off')],size='auto .5rem auto')])
        except (sqlite3.Error,ValueError,OSError) as error:
            with use_scope('KnowledgeUpdate_fields',clear=True):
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
