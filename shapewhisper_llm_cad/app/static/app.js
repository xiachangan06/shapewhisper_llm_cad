import {Viewer} from './viewer.js';
import {Lab} from './lab.js';
import {cadCount, renderProcess, stageLabel} from './process.js';

const $ = (id) => document.getElementById(id);
const state = {session: null, versions: [], displayed: null, detail: null, epoch: 0,
  viewEpoch: 0, polling: false, signature: '', submitting: false, configured: false};
const labels = {length:'长度', width:'宽度', thickness:'厚度', hole_diameter:'孔径',
  diameter:'直径', height:'高度', radius:'半径', top_thickness:'桌面厚度',
  leg_radius:'桌腿半径', leg_count:'桌腿数量', leg_offset:'桌腿偏移', wall_thickness:'壁厚',
  rim_height:'加强环高度',rim_diameter:'加强环外径',bottom_diameter:'底部直径',
  top_diameter:'顶部直径',bottom_thickness:'底厚',brim_diameter:'帽檐直径',
  brim_height:'帽檐高度',base_diameter:'底部直径',ball_radius:'球半径',
  tip_x:'尖端 X',tip_y:'尖端 Y',tip_z:'尖端 Z',overlap:'重叠高度'};
const phases = {queued:'任务已排队', generating:'正在生成建模方案', executing:'正在构建三维模型',
  validating:'正在校验并保存', repairing:'正在修复建模问题', completed:'模型已保存', failed:'任务已结束'};
let viewer = null, lab = null;
try {
  viewer = new Viewer($('canvas-host'));
  lab = new Lab(viewer,setTab);
} catch (error) {
  console.error(error);
  $('tools').hidden=true;$('tab-graphics').disabled=true;
  showViewerError('三维画布初始化失败。请使用支持 WebGL 的浏览器并启用硬件加速。参数、代码和下载仍然可用。');
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}
async function api(path, options = {}) {
  const response = await fetch(path, {headers: {'Content-Type':'application/json'}, ...options});
  const data = await response.json();
  if (!response.ok) {
    const message = Array.isArray(data.detail) ? '输入格式不正确，请检查需求与版本选择。' : data.detail;
    throw new Error(message || '请求失败，请稍后重试。');
  }
  return data;
}
function showError(message = '') {$('request-error').textContent = message; $('request-error').hidden = !message;}
function showViewerError(message) {$('viewer-error').textContent = message; $('viewer-error').hidden = !message;}
function format(value) {return Number(value).toLocaleString('zh-CN', {maximumFractionDigits:3});}
function assetUrl(vid, kind) {return `/api/assets/${state.session.id}/${vid}/${kind}`;}
function updateButtons() {
  const busy = state.submitting || !!state.session?.active_job_id;
  $('send').disabled = busy || !state.configured;
  $('send').textContent = busy ? '正在处理…' : '生成模型 ↗';
  $('new-session').disabled = state.submitting;
}
function setTab(name) {
  if(name!=='graphics'){
    for(const button of document.querySelectorAll('[data-tool]'))button.setAttribute('aria-pressed','false');
    if(lab && viewer.ruler.enabled){$('measure-enable').checked=false;lab.measure();}
  }
  for (const button of document.querySelectorAll('[data-tab]')) {
    const selected = button.dataset.tab === name;
    button.setAttribute('aria-selected', String(selected));
    $(button.dataset.tab + '-panel').hidden = !selected;
  }
}
function welcome() {
  const wrap = node('div', 'welcome');
  wrap.append(node('h3', '', '你好，今天想设计什么？'), node('p', '', '从尺寸明确的简单模型开始。生成后，你可以继续描述修改，也可以回到之前的版本。'), node('div','example-label','试试这些设计'));
  const examples = node('div', 'examples');
  for (const [symbol, title, subtitle, prompt] of [
    ['⊡','带孔板','拉伸 · 通孔','生成一块长 120 mm、宽 80 mm、厚 10 mm 的板，中心开直径 12 mm 的通孔。'],
    ['⌑','四腿圆桌','组合 · 参数化','生成直径 1000 mm、总高 750 mm 的四腿圆桌，桌面厚 30 mm，桌腿半径 30 mm。'],
    ['▱','收纳盒','薄壁 · 布尔运算','生成外尺寸 100 × 80 × 50 mm 的无盖盒，壁厚与底厚均为 3 mm。'],
    ['∟','L 形支架','连接 · 结构','生成一个外包围尺寸 60 × 40 × 50 mm 的 L 形支架，板厚 5 mm。'],
  ]) {
    const button = node('button', 'example');
    const info = node('span'); info.append(node('strong','',title),node('small','',subtitle));
    button.append(node('span','example-icon',symbol), info);
    button.addEventListener('click', () => {$('prompt').value = prompt; $('prompt').focus();});
    examples.append(button);
  }
  wrap.append(examples); return wrap;
}
function renderMessages() {
  const box = $('messages');
  const stickBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.replaceChildren();
  const jobs = Object.values(state.session?.jobs || {});
  if (!jobs.length) box.append(welcome());
  for (const job of jobs) {
    const user = node('article','message user');
    user.append(node('div','message-role','你'),node('div','message-text',job.request));
    box.append(user);
    const assistant = node('article', 'message assistant' + (job.status === 'failed' ? ' failed' : ''));
    const role = node('div','message-role'); role.append(node('b','','形语'),document.createTextNode(job.provider === 'local' ? '本地建模记录' : '设计助手'));
    const version = state.versions.find(v => v.job_id === job.id);
    let text = job.status === 'completed' ? (version?.change_summary || '模型已保存。') : job.status === 'failed' ? (job.error?.message || '本次生成未成功，已有模型已保留。') : (phases[job.status] || job.status);
    if (job.error?.category === 'clarification') text = '需要补充信息：' + text;
    if (stageLabel(job)) text=stageLabel(job);
    assistant.append(role,node('div','message-text',text));
    const tokens = (job.calls || []).reduce((sum, c) => sum + (c.usage?.total_tokens || 0), 0);
    const meta = [job.version_id, tokens ? `${format(tokens)} tokens` : '', job.calls?.length ? `${job.calls.length} 次调用` : '', job.attempts.length ? `${cadCount(job)} 次构建` : ''].filter(Boolean).join(' · ');
    if (meta) assistant.append(node('div','message-meta',meta));
    if(job.provider!=='local') {
      const info=node('button','process-link',job.geometry_plan?'几何方案与用量  ↗':'调用明细  ↗');
      info.onclick=()=>{
        renderProcess(state.session,job.id);setTab('process');$('process-panel').scrollTop=0;
        if(innerWidth<=820)$('tab-process').scrollIntoView({block:'start'});
      };
      assistant.append(info);
    }
    box.append(assistant);
  }
  if (stickBottom) box.scrollTop = box.scrollHeight;
}
function renderHistory() {
  $('version-count').textContent = state.versions.length;
  $('history').replaceChildren();
  if (!state.versions.length) $('history').append(node('p','hint','每次成功建模都会保存一个独立版本。'));
  for (const item of [...state.versions].reverse()) {
    const button = node('button','history-item' + (state.displayed === item.id ? ' selected' : ''));
    const top = node('div','history-top'); top.append(node('span','',item.id));
    if (state.session.current_version_id === item.id) top.append(node('small','','当前生效'));
    button.append(top,node('p','',item.change_summary),node('time','',new Date(item.created_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'})));
    button.addEventListener('click', () => displayVersion(item.id).catch(e => showError(e.message)));
    $('history').append(button);
  }
  const selected = new Set([...$('references').querySelectorAll('input:checked')].map(x => x.value));
  $('references').replaceChildren();
  for (const item of [...state.versions].reverse()) {
    const label = node('label'); const check = document.createElement('input'); check.type='checkbox'; check.value=item.id; check.checked=selected.has(item.id);
    check.addEventListener('change', () => {
      const count = $('references').querySelectorAll('input:checked').length;
      if (count > 5) {check.checked=false; showError('最多参考 5 个历史版本。');}
      $('reference-count').textContent = `（已选 ${$('references').querySelectorAll('input:checked').length}）`;
    });
    label.append(check,document.createTextNode(`${item.id} · ${item.change_summary}`)); $('references').append(label);
  }
  $('reference-panel').hidden = !state.versions.length;
}
function renderDetails() {
  const detail = state.detail;
  $('parameters').replaceChildren(); $('geometry').replaceChildren(); $('constraints').replaceChildren(); $('downloads').replaceChildren();
  $('copy-code').disabled = !detail;
  $('historical-banner').hidden = !detail || state.displayed === state.session?.current_version_id;
  if (!detail) {
    $('model-title').textContent = '设计空间'; $('version-badge').textContent = '等待模型';
    $('model-summary').textContent = '模型生成后，可在这里查看参数与几何信息。';
    $('code').textContent = '# 生成模型后显示参数化代码';
    $('downloads').append(node('span','hint','模型就绪后可下载')); return;
  }
  const meta = detail.metadata;
  $('model-title').textContent = state.session.title;
  $('version-badge').textContent = `${meta.id} · ${state.displayed === state.session.current_version_id ? '当前版本' : '历史快照'}`;
  $('model-summary').textContent = meta.change_summary;
  $('code').textContent = detail.code;
  $('parameters').append(node('div','group-label','设计参数'));
  for (const [name,value] of Object.entries(detail.parameters)) {
    const row=node('div','parameter-row'); const label=node('span','parameter-name',labels[name] || name);
    label.title=name; row.append(label,node('span','parameter-value',format(value))); $('parameters').append(row);
  }
  $('geometry').append(node('div','group-label','包围盒尺寸 / mm'));
  const grid=node('div','geometry-grid');
  meta.geometry.bounds_mm.forEach((value,index) => {const cell=node('div','geometry-cell'); cell.append(node('small','',['X','Y','Z'][index]),node('strong','',format(value)));grid.append(cell);});
  $('geometry').append(grid);
  for (const [label,value] of [['体积',format(meta.geometry.volume_mm3)+' mm³'],['实体数量',meta.geometry.solid_count]]) {
    const row=node('div','geometry-line');row.append(node('span','',label),node('span','',value));$('geometry').append(row);
  }
  if (meta.constraints.length) {$('constraints').append(node('div','group-label','保留的设计约束'));meta.constraints.forEach(c=>$('constraints').append(node('p','',c)));}
  for (const [kind,label] of [['step','STEP'],['stl','STL'],['obj','OBJ'],['code','Python'],['parameters','JSON']]) {
    const link=node('a','',label+' ↓');link.href=assetUrl(meta.id,kind);link.setAttribute('download','');$('downloads').append(link);
  }
}
async function displayVersion(id) {
  if (!state.session) return;
  const epoch=state.epoch, view=++state.viewEpoch, sid=state.session.id;
  lab?.cancelPending();
  if(lab)lab.endDiff();
  if (!id) {
    state.displayed=null;state.detail=null;viewer?.clear();$('empty-view').hidden=false;renderDetails();return;
  }
  const stale=()=>epoch!==state.epoch || view!==state.viewEpoch;
  $('graphics-controls').inert=true;
  try {
    const detail=await api(`/api/sessions/${sid}/versions/${id}`);
    if(stale())return;
    if(viewer){
      showViewerError('');
      if(!await viewer.load(assetUrl(id,'stl'),detail.metadata.geometry.volume_mm3))return;
    }
    if(stale())return;
    state.displayed=id;state.detail=detail;renderDetails();renderHistory();
    lab?.model(sid,detail.metadata,state.versions);
    $('empty-view').hidden=true;
  } catch(e) {
    if(!stale() && e.name!=='AbortError')showViewerError(e.message);
  } finally {
    if(!stale())$('graphics-controls').inert=false;
  }
}
function showTask() {
  const job=state.session?.jobs[state.session.active_job_id];
  $('task-status').hidden=!job;
  if (job) {
    $('task-label').textContent=stageLabel(job) || phases[job.status] || job.status;
    $('task-detail').textContent=job.active_stage
      ? `调用 ${job.calls.length+1} / ${job.max_calls} · 输出上限 ${format(job.active_budget)} tokens`
      : `已调用 ${job.calls.length} 次 · 已有版本保持可用`;
  }
  $('footer-status').textContent=job ? phases[job.status] : state.session ? `${state.versions.length} 个已保存版本 · 当前 ${state.session.current_version_id || '尚无模型'}` : '模型与版本保存在本机';
  updateButtons();
}
async function refreshSession() {
  if (!state.session) return;
  const sid=state.session.id, epoch=state.epoch;
  const [session, versions]=await Promise.all([api(`/api/sessions/${sid}`),api(`/api/sessions/${sid}/versions`)]);
  if(epoch!==state.epoch) return;
  const previous=state.session.current_version_id;
  state.session=session;state.versions=versions.versions;
  for (const option of $('sessions').options) if (option.value===sid) option.textContent=session.title;
  const signature=JSON.stringify([session.jobs,session.current_version_id]);
  if(signature!==state.signature){
    state.signature=signature;renderMessages();renderHistory();
    renderProcess(session,session.active_job_id);
  }
  if(previous!==session.current_version_id || (!state.displayed && session.current_version_id)) await displayVersion(session.current_version_id);
  showTask();
}
async function loadSession(sid) {
  ++state.epoch;++state.viewEpoch;state.signature='';state.displayed=null;state.detail=null;state.versions=[];
  state.session=null;lab?.clear();viewer?.clear();$('empty-view').hidden=false;$('references').replaceChildren();$('reference-count').textContent='';showError();
  renderDetails();renderHistory();renderMessages();renderProcess(null);
  const epoch=state.epoch, session=await api(`/api/sessions/${sid}`);
  if(epoch!==state.epoch)return;
  state.session=session;localStorage.setItem('cad-session',sid);$('sessions').value=sid;
  await refreshSession();
}
async function loadSessionList(preferred) {
  const sessions=await api('/api/sessions');
  $('sessions').replaceChildren();
  for(const item of sessions){const option=node('option','',item.title);option.value=item.id;$('sessions').append(option);}
  if(!sessions.length){const option=node('option','','新建设计');option.value='';$('sessions').append(option);return;}
  const choice=sessions.find(s=>s.id===preferred)?.id || sessions[0].id;
  await loadSession(choice);
}
async function newSession() {
  const session=await api('/api/sessions',{method:'POST',body:JSON.stringify({title:'未命名设计'})});
  await loadSessionList(session.id);$('prompt').focus();return session;
}
async function send() {
  const content=$('prompt').value.trim();
  if(!content || state.submitting || state.session?.active_job_id)return;
  showError();state.submitting=true;updateButtons();
  try {
    if(!state.session) {
      const session=await api('/api/sessions',{method:'POST',body:JSON.stringify({title:content.slice(0,28)})});
      await loadSessionList(session.id);
    }
    const refs=[...$('references').querySelectorAll('input:checked')].map(x=>x.value);
    await api(`/api/sessions/${state.session.id}/messages`,{method:'POST',body:JSON.stringify({content,
      change_mode:$('mode').value,reference_version_ids:refs,expected_revision:state.session.revision})});
    $('prompt').value='';await refreshSession();$('messages').scrollTop=$('messages').scrollHeight;
    setTab('process');$('process-panel').scrollTop=0;
  } catch(e) {showError(e.message);}
  finally {state.submitting=false;updateButtons();}
}
$('new-session').addEventListener('click',()=>newSession().catch(e=>showError(e.message)));
$('sessions').addEventListener('change',e=>loadSession(e.target.value).catch(e=>showError(e.message)));
$('send').addEventListener('click',send);
$('prompt').addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault();send();}});
document.querySelectorAll('[data-tab]').forEach(button=>button.addEventListener('click',()=>setTab(button.dataset.tab)));
$('copy-code').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(state.detail.code);$('copy-code').textContent='已复制';setTimeout(()=>$('copy-code').textContent='复制代码',1500);}catch{showError('复制失败，可以下载 Python 文件。');}});
$('restore').addEventListener('click',async()=>{
  $('restore').disabled=true;showError();
  try{await api(`/api/sessions/${state.session.id}/restore`,{method:'POST',body:JSON.stringify({version_id:state.displayed,expected_revision:state.session.revision})});await refreshSession();}
  catch(e){showError(e.message);}finally{$('restore').disabled=false;}
});

$('check-model').onclick=async()=>{
  const button=$('check-model');
  button.disabled=true;
  $('connection-label').textContent='正在检测模型接口…';
  const labels={connected:'模型列表已连通',unconfigured:'模型服务未配置',timeout:'连接超时',
    unreachable:'后端无法联网，请检查启动环境',auth:'模型服务拒绝鉴权',rate_limit:'接口限流',
    unavailable:'模型列表接口不可用'};
  try {
    const {status}=await api('/api/model-check',{method:'POST'});
    $('connection-label').textContent=labels[status] || '检测未完成';
    $('connection').firstElementChild.classList.toggle('offline',status!=='connected');
  } catch {
    $('connection-label').textContent='检测失败，请检查本机服务';
    $('connection').firstElementChild.classList.add('offline');
  } finally {button.disabled=false;}
};
async function boot() {
  try {
    const health=await api('/api/health');state.configured=health.api_configured;
    $('connection-label').textContent=health.api_configured ? `${health.model} · 已配置，未检测` : '模型服务未配置';
    $('connection').firstElementChild.classList.toggle('offline',!health.api_configured);
    await loadSessionList(localStorage.getItem('cad-session'));
    if(state.session?.active_job_id)setTab('process');
    else if(lab && state.displayed)lab.open('mesh');
    if(!state.session){renderMessages();renderDetails();}
    updateButtons();
  } catch(e){$('connection-label').textContent='服务连接失败';$('connection').firstElementChild.classList.add('offline');showError(e.message);}
}
setInterval(async()=>{
  if(state.polling || !state.session)return;
  state.polling=true;
  try{await refreshSession();}catch(e){showError(e.message);}finally{state.polling=false;}
},1800);
boot();
