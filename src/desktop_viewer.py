"""不開啟 HTTP 服務的本機 WebView2 檢視器與限縮設定橋接。"""
import json
import os
from pathlib import Path
import re
import subprocess
import threading
from urllib.parse import urlsplit
from urllib.request import url2pathname
import uuid

import local_archive
import viewer_queries

ROOT = Path(__file__).resolve().parents[1]


def external_url(payload):
    if not isinstance(payload, dict) or set(payload) != {'url'}:
        raise ValueError('外部網址格式不正確')
    url = payload['url']
    if (not isinstance(url, str) or not 1 <= len(url) <= 8192 or
            any(ord(char) <= 32 or ord(char) == 127 for char in url) or '\\' in url):
        raise ValueError('外部網址格式不正確')
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
                parsed.username is not None or parsed.password is not None):
            raise ValueError()
        parsed.port
    except ValueError:
        raise ValueError('只允許開啟 HTTP 或 HTTPS 網站') from None
    return url


def allowed_page(url, root=ROOT):
    parsed = urlsplit(str(url))
    return (parsed.scheme == 'file' and not parsed.netloc and
            Path(url2pathname(parsed.path)).resolve() == (Path(root)/'web/LineArchive.html').resolve())


class SettingsBridge:
    def __init__(self, root=ROOT, sync=None, confirm_external=None, opener=None):
        self._root = Path(root)
        if sync is None:
            from sync_control import request_sync
            sync = request_sync
        self._sync = sync
        self._lock = threading.Lock()
        self._confirm_external = confirm_external or (lambda url: False)
        self._opener = opener or os.startfile

    def save_settings(self, payload):
        fields = {'enabled','chat_names','chat_name_keywords','poll_seconds','save_images','ocr_enabled','file_extensions'}
        if not isinstance(payload,dict) or set(payload) != fields:
            raise ValueError('設定欄位不正確')
        for field in ('enabled','save_images','ocr_enabled'):
            if type(payload[field]) is not bool:
                raise ValueError('設定值不正確')
        if type(payload['poll_seconds']) is not int or not 10 <= payload['poll_seconds'] <= 3600:
            raise ValueError('同步間隔不正確')
        clean = dict(payload)
        for field in ('chat_names','chat_name_keywords'):
            values = payload[field]
            if not isinstance(values,list) or len(values)>100 or any(not isinstance(v,str) or not v.strip() or len(v)>128 or '\x00' in v for v in values):
                raise ValueError('名稱格式不正確')
            clean[field] = list(dict.fromkeys(v.strip() for v in values))
        extensions = payload['file_extensions']
        if not isinstance(extensions,list) or len(extensions)>100 or any(not isinstance(v,str) or not re.fullmatch('[a-z0-9]{1,10}',v) for v in extensions):
            raise ValueError('副檔名只能是英文字母和數字，例如 pdf、docx')
        with self._lock:
            target = self._root/'config/archive-settings.json'
            previous = json.loads(target.read_text(encoding='utf-8-sig'))
            previous.update(clean)
            temp = target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
            temp.write_bytes((json.dumps(previous,ensure_ascii=False,indent=2)+'\n').encode())
            os.replace(temp,target)
        return {'saved':True,'sync':self._sync(wait=False)}

    def viewer_bootstrap(self):
        return viewer_queries.bootstrap(self.get_progress())

    def viewer_chats(self, payload):
        return viewer_queries.chats(payload)

    def viewer_messages(self, payload):
        return viewer_queries.messages(payload)

    def file_types(self):
        return viewer_queries.file_types()

    def show_file(self, payload):
        path = self._root/viewer_queries.file_path(payload['message_id'])
        if not path.is_file():
            raise ValueError('找不到已保存的檔案')
        # 只開啟所在資料夾並選取，不直接執行別人傳來的檔案。
        subprocess.Popen(f'explorer /select,"{path}"')

    def sync_now(self):
        return self._sync()

    def get_progress(self):
        try:
            status = json.loads((self._root/'logs/status.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {'state': 'unknown', 'chat_progress': []}
        result = {key: status[key] for key in ('state', 'updated_at_ms', 'error_type') if key in status}
        fields = ('chat_id', 'name', 'type', 'stage', 'processed', 'total', 'saved')
        result['chat_progress'] = [{key: item[key] for key in fields if key in item}
                                   for item in status.get('chat_progress', []) if isinstance(item, dict)]
        return result


    def open_external(self, payload):
        url = external_url(payload)
        if not self._confirm_external(url):
            return {'opened': False}
        self._opener(url)
        return {'opened': True}


def restore_geometry(root, screens):
    default = {'width':1180,'height':800}
    try:
        value=json.loads((Path(root)/'config/viewer-window.json').read_text(encoding='utf-8'))
        if any(type(value.get(key)) is not int for key in ('x','y','width','height')):
            return default
        for screen in screens:
            if (screen.x <= value['x'] < screen.x+screen.width-100 and
                    screen.y <= value['y'] < screen.y+screen.height-80):
                return {'x':value['x'],'y':value['y'],
                        'width':max(800,min(value['width'],screen.width)),
                        'height':max(560,min(value['height'],screen.height))}
    except (OSError,ValueError,TypeError):
        pass
    return default


def save_geometry(root, window):
    # 最小化／最大化時保留最後一般視窗位置。
    form=window.native
    if str(form.WindowState) != 'Normal':
        return
    value={key:int(getattr(window,key)) for key in ('x','y','width','height')}
    target=Path(root)/'config/viewer-window.json'
    target.parent.mkdir(exist_ok=True)
    temp=target.with_suffix('.tmp')
    temp.write_text(json.dumps(value)+'\n',encoding='utf-8')
    os.replace(temp,target)


def main():
    import webview
    import clr
    threading.Thread(target=local_archive.warm, daemon=True).start()
    clr.AddReference('System.Drawing')
    clr.AddReference('System.Windows.Forms')
    from System import Action, Boolean, Func
    from System.Drawing import Icon
    from System.IO import MemoryStream
    from System.Windows.Forms import MessageBox, MessageBoxButtons, MessageBoxIcon, MessageBoxDefaultButton, DialogResult
    page=(ROOT/'web/LineArchive.html').as_uri()
    webview.settings['OPEN_EXTERNAL_LINKS_IN_BROWSER']=False
    geometry=restore_geometry(ROOT,webview.screens)
    window=webview.create_window('LINE · 本機紀錄',url=page,min_size=(800,560),**geometry)
    window.events.closing += lambda:save_geometry(ROOT,window)
    icon_path = ROOT/'web/assets/icons/line-archive.ico'

    def configure_icon():
        window.native.ShowIcon = True
        window.native.Icon = Icon(str(icon_path))

    window.events.before_show += configure_icon

    def confirm_external(url):
        def confirm():
            return MessageBox.Show(window.native,
                '即將使用預設瀏覽器前往外部網站。\n\n'+url+'\n\n確定要開啟？',
                '前往外部網站', MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2) == DialogResult.Yes
        return bool(window.native.Invoke(Func[Boolean](confirm)))

    api = SettingsBridge(confirm_external=confirm_external)
    attached=False

    def attach():
        nonlocal attached
        if attached:
            return
        attached=True
        browser=window.native.browser
        control=browser.webview
        core=control.CoreWebView2
        control.WebMessageReceived -= browser.on_script_notify

        def on_message(sender,args):
            try:
                message=json.loads(args.get_WebMessageAsJson())
                if not isinstance(message,dict) or message.get('channel')!='line-archive':
                    browser.on_script_notify(sender,args)
                    return
                if not allowed_page(str(core.Source)) or not allowed_page(str(args.Source)):
                    return
                request_id=message.get('id')
                if not isinstance(request_id,str) or len(request_id)>64:
                    return
                action=message.get('action')
                payload=message.get('payload')
                def execute():
                    try:
                        if action=='save_settings':
                            result=api.save_settings(payload)
                        elif action=='sync_now':
                            result=api.sync_now()
                        elif action=='viewer_bootstrap':
                            result=api.viewer_bootstrap()
                        elif action=='viewer_chats':
                            result=api.viewer_chats(payload)
                        elif action=='viewer_messages':
                            result=api.viewer_messages(payload)
                        elif action=='get_progress':
                            result=api.get_progress()
                        elif action=='file_types':
                            result=api.file_types()
                        elif action=='show_file':
                            result=api.show_file(payload)
                        elif action=='open_external':
                            result=api.open_external(payload)
                        else:
                            raise ValueError('不支援的操作')
                        response={'channel':'line-archive','id':request_id,'ok':True,'result':result}
                    except Exception as error:
                        response={'channel':'line-archive','id':request_id,'ok':False,'error':str(error) if isinstance(error,ValueError) else '本機操作失敗'}
                    try:
                        control.Invoke(Action(lambda:core.PostWebMessageAsJson(json.dumps(response,ensure_ascii=False))))
                    except Exception:
                        pass
                threading.Thread(target=execute,daemon=True).start()
            except (ValueError,TypeError):
                return

        def navigation(sender,args):
            if not allowed_page(str(args.Uri)):
                args.Cancel=True

        def resource(sender,args):
            if urlsplit(str(args.Request.Uri)).scheme not in ('file','data','about'):
                args.Response=core.Environment.CreateWebResourceResponse(MemoryStream(),403,'Local only','')

        control.WebMessageReceived += on_message
        core.NavigationStarting += navigation
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
        core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All)
        core.WebResourceRequested += resource

    def loaded():
        window.native.Invoke(Action(attach))
        window.evaluate_js("window.dispatchEvent(new Event('archive-host-ready'))")

    window.events.loaded += loaded
    webview.start(gui='edgechromium',http_server=False,private_mode=True,
                  storage_path=str(ROOT/'data/viewer-profile'),icon=str(icon_path))


if __name__=='__main__':
    try:
        # 先載入 CLR，不啟動額外伺服器。
        import clr
        main()
    except Exception as error:
        (ROOT/'logs').mkdir(exist_ok=True)
        (ROOT/'logs/viewer-error.json').write_text(json.dumps({'error_type':type(error).__name__})+'\n',encoding='utf-8')
        raise
