const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};
const fmt = value => value == null ? '—' : value.toLocaleString('zh-CN', {maximumFractionDigits:2});
const stages = {plan:'几何方案', code:'编写代码', direct:'直接生成'};
const levels = {complex:'复杂', medium:'中等', simple:'简单', parameters:'调参'};
export const stageLabel = job => job.active_stage ?
  (job.active_hint ? '正在修复 · ' : '正在生成 · ') + stages[job.active_stage] : null;

export function cadCount(job) {
  return job.attempts.filter(a => a.error?.operation !== 'policy').length;
}
function row(left,right,cls='process-pair') {
  const line=el('div',cls);
  line.append(el('span','',left), el('strong','',right));
  return line;
}
function preview(sections) {
  const box=el('div','section-preview');
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 250 164');
  svg.setAttribute('aria-label','方案截面和中心线的正投影');
  svg.setAttribute('role','img');
  const shape=(tag,attrs)=>{
    const s=document.createElementNS(svg.namespaceURI,tag);
    for (const [k,v] of Object.entries(attrs)) s.setAttribute(k,v);
    svg.append(s);
    return s;
  };
  const slider=el('input');
  slider.type='range'; slider.min=0; slider.max=sections.length-1; slider.value=slider.max;
  slider.setAttribute('aria-label','选择放样截面');
  const label=el('div','section-reading');
  const axis=el('button','text-button','切换到 YZ');
  axis.type='button';
  const title=row('圆截面 · XZ','');
  title.lastChild.replaceWith(axis);
  let index=0;
  function draw(){
    svg.replaceChildren();
    const min=Math.min(...sections.map(s=>s[index]-s[3]));
    const max=Math.max(...sections.map(s=>s[index]+s[3]));
    const low=sections[0][2], high=sections.at(-1)[2];
    const scale=Math.min(216/(max-min),134/(high-low||1));
    const x=v=>125+(v-(max+min)/2)*scale, y=z=>82-(z-(high+low)/2)*scale;
    const path=side=>sections.map(s=>x(s[index]+side*s[3])+','+y(s[2]));
    shape('polygon',{points:[...path(-1),...path(1).reverse()].join(' '),fill:'#e0efeb',stroke:'#5b9a90'});
    shape('polyline',{points:path(0).join(' '),fill:'none',stroke:'#197f74','stroke-dasharray':'4 3'});
    sections.forEach((s,i)=>{
      const pick=Number(slider.value)===i;
      shape('line',{x1:x(s[index]-s[3]),x2:x(s[index]+s[3]),y1:y(s[2]),y2:y(s[2]),stroke:pick?'#c77032':'#a3c9c1','stroke-width':pick?2.5:1});
      shape('circle',{cx:x(s[index]),cy:y(s[2]),r:pick?3.4:1.7,fill:pick?'#c77032':'#237c72'});
    });
    const s=sections[+slider.value];
    label.textContent=(+slider.value+1)+' / '+sections.length+'　中心 ('+s.slice(0,3).map(fmt).join(', ')+')　R '+fmt(s[3])+' mm';
  }
  axis.onclick=()=>{
    index=1-index;
    title.firstChild.textContent='圆截面 · '+(index?'YZ':'XZ');
    axis.textContent='切换到 '+(index?'XZ':'YZ');
    draw();
  };
  slider.oninput=draw;
  box.append(title,svg,slider,label,el('small','','方案示意 · 成品尺寸请用「测量」核对'));
  draw();
  return box;
}
function usage(job){
  const calls=job.calls || [];
  const card=el('div','token-card');
  const sum=k=>{
    const values=calls.map(c=>c.usage?.[k]).filter(Number.isFinite);
    return values.length ? values.reduce((a,b)=>a+b,0) : null;
  };
  const input=sum('prompt_tokens'), output=sum('completion_tokens'), total=sum('total_tokens');
  const heading=el('div','usage-title','Token 用量');
  heading.append(el('strong','',fmt(total)));
  card.append(heading);
  if (input+output>0) {
    const split=el('div','usage-split');
    const bar=el('div');
    bar.style.width=(input/(input+output)*100)+'%';
    split.append(bar);
    card.append(split,row('输入 '+fmt(input),'输出 '+fmt(output),'token-key'));
  }
  const seconds=(Date.parse(job.finished_at)-Date.parse(job.created_at))/1000;
  card.append(row(calls.length+' 次调用 · '+cadCount(job)+' 次构建',Number.isFinite(seconds)?fmt(seconds)+' 秒':'进行中'));
  if(calls.some(c=>c.usage?.total_tokens==null))card.append(el('small','','仅统计已返回用量的调用'));
  for (const [i,call] of calls.entries()){
    const line=el('div','usage-call');
    const name=stages[call.stage] || '模型调用';
    line.append(row((i+1)+' · '+name+(call.repair_hint?' / 修复':''),fmt(call.usage?.total_tokens)));
    const n=call.usage?.completion_tokens;
    line.append(el('small','','输入 '+fmt(call.usage?.prompt_tokens)+'　输出 '+fmt(n)+(call.budget?' / '+fmt(call.budget):'')));
    if(call.budget && Number.isFinite(n)){
      const bar=el('progress');
      bar.max=call.budget; bar.value=n;
      bar.setAttribute('aria-label',name+'输出用量');
      line.append(bar,el('small','',fmt(n*100/call.budget)+'%'));
    }
    if(call.repair_hint)line.append(el('p','repair-note',call.repair_hint));
    if(call.error)line.append(el('p','call-error',call.error.message));
    card.append(line);
  }
  return card;
}
export function renderProcess(session, preferred){
  const select=document.getElementById('process-job');
  const report=document.getElementById('process-report');
  const jobs=Object.values(session?.jobs||{}).reverse();
  const choice=preferred || select.value;
  select.replaceChildren();
  select.hidden=!jobs.length;
  for(const [i,j] of jobs.entries()){
    const name=j.version_id || (j.status==='failed'?'未完成':'进行中');
    select.add(new Option((jobs.length-i)+' · '+name+' · '+j.request.replace(/\s+/g,' ').slice(0,24),j.id));
  }
  select.value=jobs.find(j=>j.id===choice)?.id || jobs[0]?.id || '';
  function show(){
    const job=session?.jobs[select.value];
    report.replaceChildren();
    if(!job){report.append(el('p','hint','提交建模需求后，这里会显示生成步骤与 Token 消耗。'));return;}
    const design=job.geometry_plan;
    report.append(row(levels[job.complexity] || '历史记录',job.model),el('p','process-request',job.request));
    if(job.active_stage){
      report.append(el('div','process-live',stageLabel(job)+' · 上限 '+fmt(job.active_budget)));
      if(job.active_hint)report.append(el('p','repair-note',job.active_hint));
    }
    if(job.provider!=='local'){
      const card=usage(job);
      if(design){
        const details=el('details','usage-details');
        details.append(el('summary','','逐次调用明细'));
        details.append(...card.querySelectorAll('.usage-call'));
        if(details.children.length>1)card.append(details);
      }
      report.append(card);
    }else report.append(el('p','hint','本地示例未调用模型。'));
    if(design){
      report.append(el('h3','','几何方案'),el('p','process-summary',design.summary));
      if(design.sections.length>1)report.append(preview(design.sections));
      const steps=el('ol','process-steps');
      for(const step of design.steps){
        const item=el('li');
        item.append(el('strong','',step.title),el('p','',step.detail));
        steps.append(item);
      }
      report.append(steps);
      const details=el('details','design-params');
      details.append(el('summary','','方案参数 · '+Object.keys(design.parameters).length));
      for(const [name,value] of Object.entries(design.parameters))details.append(row(name,fmt(value)));
      report.append(details);
    }
    if(job.error && job.status==='failed')report.append(el('p','call-error',job.error.message));
    for(const a of job.attempts){
      if(a.error)report.append(el('p','call-error','第 '+a.number+' 次'+(a.error.operation==='policy'?'代码检查':'构建')+' · '+a.error.message));
    }
  }
  select.onchange=()=>{show();report.parentElement.scrollTop=0;};
  show();
}
