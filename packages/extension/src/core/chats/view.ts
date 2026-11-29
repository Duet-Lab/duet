export interface ChatRow { id: string; title: string; cwd: string; updatedAt: number; createdAt?: number | null }
export interface ProviderView {
    provider: 'claude' | 'codex'; sessions: ChatRow[]; complete: boolean; loading: boolean; warnings: string[]; total?: number;
}
/** One agent tile of the Claude card (DUE069). */
export interface AgentTileView { name: string; description: string; icon: string }
/** A line of the Claude card under the tiles: why a press did nothing, or how a launch ended. «Открыть журнал» with `log`. */
export interface AgentLine { kind: 'error' | 'warning'; text: string; log: boolean }
/**
 * The agents part of the Claude card: the tiles, or one line instead of them;
 * whether the card opens a chat (`busy`: an agent launch or the plain chat —
 * the tiles and the plain-chat link are disabled); the tile being waited on,
 * null while the plain chat holds `busy` (its link then shows the wait);
 * the last line.
 */
export interface AgentCardView {
    loading: boolean;
    empty: { text: string; warning: boolean } | null;
    tiles: AgentTileView[];
    busy: boolean;
    waiting: string | null;
    line: AgentLine | null;
}
export interface ChooserState {
    context: string;
    error: string;
    busy: boolean;
    status: string;
    providers: ProviderView[];
    recoveryDirectory?: string;
    pending: { operation: string; name: string; phase: string; canOpen?: boolean }[];
    /** The agents of the Claude card; absent until the host has read them. */
    agents?: AgentCardView;
}
/** Short explanation stays next to the disabled action, not only in a distant banner. */
export function creationBlockedReason(state: ChooserState, provider: ProviderView): string {
    if (state.busy) { return 'Дождитесь завершения текущего действия или нажмите «Отмена».'; }
    if (provider.provider === 'claude') { return ''; }
    if (state.recoveryDirectory) { return 'Журнал восстановления недоступен. Откройте его папку и исправьте запись, затем нажмите «Обновить».'; }
    if (state.error) { return 'Сначала устраните ошибку, указанную выше, и нажмите «Обновить».'; }
    if (state.pending.length) { return 'Сначала откройте сохранённый чат или уберите незавершённую подготовку выше.'; }
    if (provider.loading) { return 'Подождите: загружаем и проверяем историю сессий.'; }
    if (!provider.complete) { return 'Подсчёт сессий неполон. Нажмите «Обновить»; подробности приведены ниже.'; }
    return '';
}

export function chatCreationLabel(createdAt: number | null | undefined, now = Date.now()): string {
    if (typeof createdAt !== 'number' || !Number.isFinite(createdAt) || createdAt <= 0) { return 'Дата создания неизвестна'; }
    const elapsed = Math.max(0, now - createdAt);
    if (elapsed < 60000) { return 'Только что'; }
    if (elapsed < 3600000) { return new Intl.RelativeTimeFormat('ru-RU').format(-Math.floor(elapsed / 60000), 'minute'); }
    const date = new Date(createdAt), today = new Date(now);
    if (date.toDateString() === today.toDateString()) { return 'Сегодня'; }
    today.setDate(today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) { return 'Вчера'; }
    return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
}

/** All user-controlled text arrives by postMessage and is inserted with textContent. */
export function chooserHtml(nonce: string): string {
    if (!/^[a-zA-Z0-9+/=]+$/.test(nonce)) { throw new Error('Некорректный ключ безопасности вкладки.'); }
    return `<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'nonce-${nonce}';">
<style nonce="${nonce}">
:root{color-scheme:light dark}*{box-sizing:border-box}body{margin:0;color:var(--vscode-foreground);background:var(--vscode-editor-background);font:var(--vscode-font-size)/1.5 var(--vscode-font-family)}main{max-width:1060px;margin:auto;padding:48px 36px}.intro{min-width:0}.context,.note,.warning,.error,.recovery,footer{overflow-wrap:anywhere}header{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;margin-bottom:36px}h1{font-weight:600;font-size:26px;margin:0 0 6px}h2{font-weight:600;font-size:18px;margin:0}p{margin:8px 0}.muted,.cwd,time{color:var(--vscode-descriptionForeground)}.context{display:block;margin-top:12px;font-size:13px}.providers{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(310px,100%),1fr));gap:24px}.provider{min-width:0;overflow:hidden;border:1px solid var(--vscode-panel-border);border-radius:10px;padding:24px}.new{margin-top:20px;width:100%;font-weight:600}.label{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--vscode-descriptionForeground);margin:28px 0 10px}.rows{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:4px}button{font:inherit;cursor:pointer;border:1px solid transparent;border-radius:5px;padding:8px 13px;background:var(--vscode-button-background);color:var(--vscode-button-foreground)}button:hover{background:var(--vscode-button-hoverBackground)}button:disabled{opacity:.55;cursor:default}button:focus-visible{outline:2px solid var(--vscode-focusBorder);outline-offset:3px}.secondary{background:var(--vscode-button-secondaryBackground);color:var(--vscode-button-secondaryForeground)}.secondary:hover{background:var(--vscode-button-secondaryHoverBackground)}.row{display:block;min-width:0;max-width:100%;overflow:hidden;text-align:left;color:var(--vscode-foreground);background:transparent;border:1px solid transparent;width:100%;padding:12px 9px}.row:hover{background:var(--vscode-list-hoverBackground)}.row-top{display:flex;min-width:0;width:100%;justify-content:space-between;gap:16px;align-items:baseline}.title{display:block;min-width:0;flex:1 1 0;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.cwd{display:block;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;margin-top:3px}time{flex:0 1 auto;min-width:0;max-width:48%;overflow:hidden;text-overflow:ellipsis;font-size:11px;white-space:nowrap}.note{font-size:12px;color:var(--vscode-descriptionForeground);margin-top:12px}.warning,.error,.recovery{padding:12px 16px;margin:16px 0;border:1px solid var(--vscode-panel-border);border-radius:6px}.error{color:var(--vscode-errorForeground)}.warning{color:var(--vscode-editorWarning-foreground)}.progress{margin:20px 0;display:flex;align-items:center;justify-content:space-between;gap:12px}.empty{padding:48px 0;color:var(--vscode-descriptionForeground)}.recovery button{margin-right:8px;margin-top:8px}footer{font-size:12px;color:var(--vscode-descriptionForeground);margin-top:24px}.agents{display:grid;grid-template-columns:repeat(auto-fill,minmax(max(min(180px,100%),calc(50% - 4px)),1fr));gap:8px;min-width:0}.tile{display:flex;align-items:center;gap:12px;min-width:0;width:100%;min-height:58px;padding:10px 14px;text-align:left;font-weight:400;color:var(--vscode-button-secondaryForeground);background:var(--vscode-button-secondaryBackground);border:1px solid var(--vscode-button-border,transparent);border-radius:6px}.tile:hover,.tile.pressed{background:var(--vscode-button-secondaryHoverBackground,var(--vscode-list-hoverBackground));border-color:var(--vscode-focusBorder)}.tile:disabled:hover{background:var(--vscode-button-secondaryBackground);color:var(--vscode-button-secondaryForeground)}.tile.pressed{cursor:progress;border-color:var(--vscode-focusBorder)}.tile:focus-visible{outline-offset:2px}.tile-icon{flex:0 0 auto;width:28px;overflow:hidden;white-space:nowrap;font-size:22px;line-height:1;text-align:center}.tile-text{display:flex;flex-direction:column;gap:2px;flex:1 1 auto;min-width:0}.tile-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}.tile-desc{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;color:var(--vscode-descriptionForeground)}.tile-desc.busy{display:flex;align-items:center;gap:6px}.spinner{flex:0 0 auto;width:11px;height:11px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:spin .8s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.spinner{animation:none;border-right-color:currentColor;opacity:.6}}.link{padding:2px 0;border:0;background:none;color:var(--vscode-textLink-foreground);font-weight:400;text-align:left}.link:hover{background:none;color:var(--vscode-textLink-activeForeground);text-decoration:underline}.link:disabled:hover{color:var(--vscode-textLink-foreground);text-decoration:none}.link:focus-visible{outline-offset:2px}.link[aria-busy=true]{cursor:progress}.plain{display:block;margin-top:12px}.plain-busy{display:inline-flex;align-items:center;gap:6px;margin-left:10px;font-size:12px;color:var(--vscode-descriptionForeground)}.label.lead{margin-top:16px}.history-note{margin:0 0 8px}.agent-empty{margin:0;font-size:12px;color:var(--vscode-descriptionForeground);overflow-wrap:anywhere}.agent-empty.attention{color:var(--vscode-editorWarning-foreground)}.agent-line{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;margin:12px 0 0;padding:8px 12px;border:1px solid transparent;border-radius:4px;font-size:12px;color:var(--vscode-foreground)}.agent-line>span{flex:1 1 220px;min-width:0;overflow-wrap:anywhere}.agent-line.error{background:var(--vscode-inputValidation-errorBackground);border-color:var(--vscode-inputValidation-errorBorder)}.agent-line.warning{background:var(--vscode-inputValidation-warningBackground);border-color:var(--vscode-inputValidation-warningBorder)}[hidden]{display:none!important}@media(max-width:550px){main{padding:24px 18px}header{flex-direction:column}.provider{padding:18px}}
</style></head><body><main id="root" aria-label="Выбор чата"></main><script nonce="${nonce}">
const api = acquireVsCodeApi();
const root = document.getElementById('root');
const creationBlockedReason = ${creationBlockedReason.toString()};
const creationLabel = ${chatCreationLabel.toString()};
function el(tag, text, cls) { const node = document.createElement(tag); if(text!==undefined) node.textContent=text; if(cls) node.className=cls; return node; }
function button(text, action, key, extra, disabled) { const node=el('button',text); node.type='button'; node.dataset.focus=key; node.disabled=!!disabled; node.addEventListener('click',()=>api.postMessage(Object.assign({action},extra||{}))); return node; }
function renderAgents(panel, state) {
 const card=state.agents;const waiting=!!(card&&(card.busy||card.waiting!==null));const plainOpening=!!(card&&card.busy&&card.waiting===null);
 panel.append(el('div','Новый чат с агентом','label lead'));
 if(!card||card.loading){const loading=el('p','Загружаем агентов…','agent-empty');loading.setAttribute('role','status');panel.append(loading);}
 else if(card.empty){const empty=el('p',card.empty.text,card.empty.warning?'agent-empty attention':'agent-empty');empty.setAttribute('role','status');panel.append(empty);}
 else{
  const grid=el('div',undefined,'agents');grid.setAttribute('role','group');grid.setAttribute('aria-label','Агенты');
  for(const tile of card.tiles){
   const pressed=card.waiting===tile.name;const node=button('','agent','agent-'+tile.name,{name:tile.name},state.busy||(waiting&&!pressed));
   node.className=pressed?'tile pressed':'tile';node.title=tile.description;
   if(pressed){node.setAttribute('aria-disabled','true');node.setAttribute('aria-busy','true');}
   if(tile.icon){const icon=el('span',tile.icon,'tile-icon');icon.setAttribute('aria-hidden','true');node.append(icon);}
   const text=el('span',undefined,'tile-text');text.append(el('span',tile.name,'tile-name'));
   if(pressed){const status=el('span',undefined,'tile-desc busy');status.setAttribute('role','status');const spin=el('span',undefined,'spinner');spin.setAttribute('aria-hidden','true');status.append(spin,el('span','Открываю…'));text.append(status);}
   else{text.append(el('span',tile.description,'tile-desc'));}
   node.append(text);grid.append(node);
  }
  panel.append(grid);
 }
 if(card&&card.line){const line=el('div',undefined,'agent-line '+card.line.kind);line.setAttribute('role',card.line.kind==='error'?'alert':'status');line.append(el('span',card.line.text));if(card.line.log){const log=button('Открыть журнал','agent-log','agent-log');log.className='link';line.append(log);}panel.append(line);}
 const plain=button('Обычный чат без агента','plain-chat','plain-chat',null,state.busy||(waiting&&!plainOpening));plain.className='link plain';if(plainOpening){plain.setAttribute('aria-disabled','true');plain.setAttribute('aria-busy','true');const status=el('span',undefined,'plain-busy');status.setAttribute('role','status');const spin=el('span',undefined,'spinner');spin.setAttribute('aria-hidden','true');status.append(spin,el('span','Открываю…'));plain.append(status);}panel.append(plain);
}
function render(state) {
 const focused=document.hasFocus()&&document.activeElement&&document.activeElement.dataset.focus;
 const fragment=document.createDocumentFragment();
 const head=el('header'); const intro=el('div'); intro.className='intro';intro.append(el('h1','Новый чат'),el('div','Начните новый разговор или продолжите недавний.','muted'),el('span',state.context||'Текущее рабочее пространство','context')); head.append(intro,button('Обновить','refresh','refresh',null,state.busy)); fragment.append(head);
 if(state.error){const error=el('p',state.error,'error');error.setAttribute('role','alert');fragment.append(error);}
 if(state.recoveryDirectory){const recoveryFolder=button('Открыть папку журнала','recovery-folder','recovery-folder');recoveryFolder.className='secondary';fragment.append(recoveryFolder);}
 if(state.busy){const progress=el('div',undefined,'progress');const status=el('span',state.status||'Готовим чат…');status.setAttribute('role','status');progress.append(status,button('Отмена','cancel','cancel'));fragment.append(progress);}
 for(const pending of state.pending){const recovery=el('section',undefined,'recovery');recovery.append(el('strong',pending.name),el('p','Предыдущая подготовка не передана редактору. Откройте сохранённый чат или уберите только эту незавершённую подготовку.','note'),button('Открыть сохранённый чат','recover','recover-'+pending.operation,{operation:pending.operation},state.busy||!pending.canOpen),button('Убрать подготовку','discard','discard-'+pending.operation,{operation:pending.operation},state.busy));fragment.append(recovery);}
 if(!state.providers.length){fragment.append(el('p','Нет доступных расширений чата. Установите или включите Codex либо Claude Code, чтобы пользоваться чатами в этом окне.','empty'));}
 const columns=el('div',undefined,'providers');
 for(const provider of state.providers){
  const claude=provider.provider==='claude';const name=claude?'Claude':'Codex';const panel=el('section',undefined,'provider');panel.setAttribute('aria-label','Чаты '+name);panel.append(el('h2',name));
  if(claude){renderAgents(panel,state);}
  else{
   panel.append(el('p','Новый разговор в текущем рабочем пространстве.','note'));
   const reason=creationBlockedReason(state,provider);const reasonId='new-reason-'+provider.provider;
   const create=button('Новая вкладка','new','new-'+provider.provider,{provider:provider.provider},!!reason);create.className='new';panel.append(create);
   if(reason){create.title=reason;create.setAttribute('aria-describedby',reasonId);const hint=el('p',reason,'note');hint.id=reasonId;hint.setAttribute('role','status');panel.append(hint);}
   panel.append(el('p','До открытия вкладки выполняется первое сообщение Codex с полным доступом к файлам, без запросов подтверждения.','note'));
  }
  panel.append(el('div','Последние сессии','label'));
  if(claude){panel.append(el('p','Открытие чатов Claude из истории пока не подключено.','note history-note'));}
  if(provider.loading){const loading=el('p','Загружаем локальную историю…','muted');loading.setAttribute('role','status');panel.append(loading);}
  for(const message of provider.warnings){panel.append(el('p',message,'warning'));}
  if(!provider.loading&&!provider.sessions.length){panel.append(el('p',provider.complete?'Подходящих сессий пока нет.':'Нет проверенных сессий для показа. Нажмите «Обновить», чтобы повторить.','muted'));}
  const rows=el('div',undefined,'rows');
  for(const session of provider.sessions){const row=button('','open','session-'+provider.provider+'-'+session.id,{provider:provider.provider,id:session.id},state.busy);row.className='row';row.title=session.title+'\\n'+session.cwd+(claude?'\\nОткрытие чатов Claude пока не подключено.':'');const top=el('span',undefined,'row-top');const time=el('time',creationLabel(session.createdAt));if(session.createdAt){time.title='Создан: '+new Date(session.createdAt).toLocaleString('ru-RU');time.dateTime=new Date(session.createdAt).toISOString();}top.append(el('span',session.title,'title'),time);row.append(top,el('span',session.cwd,'cwd'));rows.append(row);}
  panel.append(rows);if(provider.total>provider.sessions.length)panel.append(button('Показать ещё','more','more-'+provider.provider,{provider:provider.provider},state.busy));columns.append(panel);
 }
 fragment.append(columns,el('footer','Показываем чаты по первому запросу пользователя и рабочим директориям этого окна. Старые вкладки Codex могут называться «Codex», даже если имя в истории сохранено верно.'));
 root.replaceChildren(fragment);
 if(focused){const target=Array.from(root.querySelectorAll('button')).find(node=>node.dataset.focus===focused&&!node.disabled)||root.querySelector('[data-focus="cancel"]')||root.querySelector('[data-focus="new-codex"]:not([disabled])')||root.querySelector('button:not([disabled])');if(target)target.focus({preventScroll:true});}
}
window.addEventListener('message',event=>{if(event.data&&event.data.type==='state')render(event.data.state);});
api.postMessage({action:'ready'});
</script></body></html>`;
}
