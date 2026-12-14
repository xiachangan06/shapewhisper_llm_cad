import {colors} from './viewer.js';

const $=id=>document.getElementById(id);
const all=selector=>document.querySelectorAll(selector);
const angles=[.8,.4,.2,.1,.05,.025];
const number=(n,d=3)=>n.toLocaleString('zh-CN',{maximumFractionDigits:d});
const pressed=(node,value)=>node.setAttribute('aria-pressed',String(value));
function row(id,title,value,color) {
  const box=document.createElement('div'), label=document.createElement('dt'), text=document.createElement('dd');
  if(color) {
    const swatch=document.createElement('i');swatch.className='swatch';swatch.style.background=color;
    label.append(swatch);
  }
  label.append(title);text.textContent=value;
  box.append(label,text);$(id).append(box);
}
function message(id,text='') {$(id).textContent=text;$(id).hidden=!text;}

export class Lab {
  constructor(viewer,setTab) {
    this.v=viewer;
    this.tab=setTab;
    this.tool='mesh';
    this.axis='y';
    this.flip=true;
    this.level=3;
    this.status=document.querySelector('.axis-note');
    for(const button of all('[data-tool]')) button.onclick=()=>this.open(button.dataset.tool);
    $('tab-graphics').onclick=()=>this.open(this.tool);
    $('quality').oninput=()=>this.remesh();
    $('quality-reset').onclick=()=>{$('quality').value=3;this.remesh();};
    for(const id of ['shader','azimuth','intensity','power','vectors']) $(id).oninput=()=>this.shade();
    for(const button of all('[data-proj]')) button.onclick=()=>{
      viewer.ortho=button.dataset.proj==='orthographic';
      viewer.frame(viewer.view);this.views();
    };
    for(const button of all('[data-view]')) button.onclick=()=>{
      viewer.quad=false;
      if(button.dataset.view!=='iso') viewer.ortho=true;
      viewer.frame(button.dataset.view);this.views();
    };
    $('multi').onclick=()=>{viewer.quad=!viewer.quad;viewer.frame();this.views();};
    $('reset-view').onclick=()=>{viewer.quad=false;viewer.ortho=false;viewer.reset();this.views();};
    $('wireframe').onclick=()=>{this.endDiff();pressed($('wireframe'),viewer.toggleWireframe());};
    for(const button of all('[data-axis]')) button.onclick=()=>{
      this.axis=button.dataset.axis;$('cut-enable').checked=true;this.slice();
    };
    $('slice').oninput=()=>{$('cut-enable').checked=true;this.slice();};
    $('midpoint').onclick=()=>{$('slice').value=500;$('slice').oninput();};
    $('flip').onclick=()=>{this.flip=!this.flip;$('slice').oninput();};
    $('cut-enable').onchange=$('cap').onchange=()=>this.slice();
    $('measure-enable').onchange=()=>this.measure();
    $('snap').onchange=()=>{viewer.ruler.snap=$('snap').checked;};
    $('clear-measure').onclick=()=>viewer.ruler.clear();
    viewer.ruler.changed=(points,miss)=>this.reading(points,miss);
    $('baseline').onchange=()=>{this.endDiff();this.direction();};
    $('diff').onclick=()=>this.compare();
    $('only-changes').onchange=()=>{
      for(const mesh of viewer.regions) if(mesh.name==='common')mesh.visible=!$('only-changes').checked;
      viewer.draw();
    };
    this.views();this.shade();this.clear();
  }
  open(name) {
    if(this.tool==='measure' && name!=='measure') {
      $('measure-enable').checked=false;this.measure();
    }
    if(!['compare','view'].includes(name)) this.endDiff();
    this.tool=name;
    this.tab('graphics');
    for(const button of all('[data-tool]')) pressed(button,button.dataset.tool===name);
    for(const panel of all('[data-pane]'))panel.hidden=panel.dataset.pane!==name;
    $('graphics-panel').scrollTop=0;
    if(name==='measure' && this.meta){
      $('measure-enable').checked=true;this.measure();
    }
  }
  clear(){
    this.meta=null;
    $('graphics-controls').inert=false;
    this.cancelPending();
    this.endDiff();
    $('measure-enable').checked=$('cut-enable').checked=false;
    this.measure();
    this.v.clip(null);
    this.status.textContent='Z 轴向上  /  mm';
    $('graphics-empty').hidden=false;
    $('graphics-controls').hidden=true;
    message('mode-hint');message('view-notice');
  }
  cancelPending() {
    clearTimeout(this.timer);
    if(this.loading && this.meta)this.stats();
    this.seq=(this.seq||0)+1;
    this.v.cancelLoad();
    $('quality').value=this.level;
    $('angle').textContent=angles[this.level]+' rad';
    this.loading=false;
    $('diff').disabled=false;
    message('view-notice');
  }
  model(sid,meta,versions) {
    this.clear();
    this.meta=meta;
    this.originalUrl='/api/assets/'+sid+'/'+meta.id+'/stl';
    this.path='/api/sessions/'+sid+'/versions/'+meta.id;
    $('graphics-empty').hidden=true;$('graphics-controls').hidden=false;
    this.level=3;
    $('quality').value=this.level;
    this.stats();
    $('slice').value=500;this.flip=true;this.slice();
    const other=versions.filter(v=>v.id!==meta.id);
    $('compare-empty').hidden=!!other.length;
    $('compare-setup').hidden=!other.length;
    $('baseline').replaceChildren(...other.map(v=>new Option(v.id+' · '+v.change_summary,v.id)));
    if(other.length)$('baseline').value=meta.parent_version_id||other[0].id;
    this.direction();
    if(!$('graphics-panel').hidden)this.open(this.tool);
  }
  stats() {
    const {triangles,volume,bytes,error}=this.v.stats;
    const angle=angles[this.level];
    const cad=this.meta.geometry.volume_mm3;
    $('angle').textContent=angle+' rad';
    $('stats').replaceChildren();
    row('stats','三角形',number(triangles));
    row('stats','STL 大小',number(bytes/1000,2)+' kB');
    row('stats','CAD 体积',number(cad)+' mm³');
    row('stats','网格体积',number(volume)+' mm³');
    row('stats','体积差',(error>0?'+':'')+number(error,5)+' mm³');
    row('stats','相对误差',number(Math.abs(error/cad)*100,6)+'%');
    this.status.textContent=number(triangles)+' 面 · ΔV '+number(error)+' mm³';
    $('mesh-link').href=this.level===3 ? this.originalUrl
      : this.path+'/mesh?angle='+angle;
  }
  remesh() {
    const level=+$('quality').value;
    this.cancelPending();
    $('quality').value=level;
    const angle=angles[level];
    $('angle').textContent=angle+' rad';
    this.loading=true;
    $('diff').disabled=true;
    $('mesh-link').removeAttribute('href');
    const seq=this.seq;
    message('view-notice','正在重新剖分，面数与误差仍对应上一次结果…');
    this.timer=setTimeout(async()=>{
      try {
        const url=level===3?this.originalUrl:this.path+'/mesh?angle='+angle;
        const ok=await this.v.load(url,this.meta.geometry.volume_mm3,true);
        if(!ok || this.seq!==seq)return;
        this.level=level;
        this.slice();
        message('view-notice');
      } catch(e) {
        if(this.seq===seq) message('view-notice',e.message);
      } finally {
        if(this.seq===seq) {
          $('quality').value=this.level;this.stats();
          this.loading=false;$('diff').disabled=false;
        }
      }
    },140);
  }
  shade() {
    const mode=$('shader').value;
    $('lighting').hidden=mode==='normals';
    $('shine').hidden=mode!=='blinn';
    for(const id of ['azimuth','intensity','power'])$(id+'-out').textContent=$(id).value+(id==='azimuth'?'°':'');
    $('shader-hint').textContent={
      pbr:'金属度 0.18，粗糙度 0.57。使用半球光与两个方向光。',
      lambert:'漫反射强度由法线与光线方向的夹角决定。',
      blinn:'视线和光线的半程向量决定高光位置。指数越大，高光越集中。',
      normals:'世界坐标法线的 X、Y、Z 分量分别映射为红、绿、蓝。'
    }[mode];
    this.v.style={mode,azimuth:+$('azimuth').value,intensity:+$('intensity').value,
      power:+$('power').value,vectors:$('vectors').checked};
    this.v.shade();
  }
  views() {
    for(const b of all('[data-proj]'))pressed(b,(b.dataset.proj==='orthographic')===this.v.ortho);
    for(const b of all('[data-view]'))pressed(b,b.dataset.view===this.v.view&&!this.v.quad);
    pressed($('multi'),this.v.quad);
  }
  slice() {
    this.v.ruler.clear();
    for(const b of all('[data-axis]'))pressed(b,b.dataset.axis===this.axis);
    const active=$('cut-enable').checked;
    const positive=this.axis==='y'?this.flip:!this.flip;
    const result=this.v.clip(active?this.axis:null,$('slice').value/1000,positive,$('cap').checked);
    $('cut-pos').textContent=result?number(result.distance)+' mm':'未剖切';
    $('slice-info').textContent=result?
      '保留 '+this.axis.toUpperCase()+(positive?' ≥ ':' ≤ ')+number(result.distance)+' mm。'+
      (result.area===null?'截线未闭合，仅显示轮廓。':'网格截面积约 '+number(result.area)+' mm²。'):
      '选取一个方向，拖动滑块查看内部。橙色表示剖切面。';
  }
  measure() {
    this.v.ruler.enabled=$('measure-enable').checked;
    this.v.renderer.domElement.style.cursor=this.v.ruler.enabled?'crosshair':'';
    this.v.ruler.clear();
  }
  reading(points,miss){
    $('points').replaceChildren();
    for(const [i,p] of points.entries()) row('points',i?'B':'A',p.toArray().map(x=>number(x)).join(', '));
    $('length').textContent=points.length===2?number(points[0].distanceTo(points[1]))+' mm':'— mm';
    message('mode-hint',this.v.ruler.enabled?(miss?'请点击模型表面':['选择起点 A','选择终点 B','单击重新测量'][points.length]):'');
  }
  direction() {
    $('direction').textContent=$('baseline').value+' → '+this.meta.id+' （当前查看）';
  }
  endDiff() {
    this.diffRequest?.abort();this.diffRequest=null;
    if(this.v.regions.length) {
      this.v.hideDiff();
      if(this.meta)this.stats();
      message('mode-hint');
    }
    if(!this.loading)message('view-notice');
    $('regions').hidden=true;
    $('only-changes').checked=false;
    $('diff').textContent='计算差异';pressed($('diff'),false);
  }
  async compare() {
    if(this.diffRequest || this.v.regions.length){this.endDiff();return;}
    if(!this.meta||!$('baseline').value||this.loading)return;
    $('cut-enable').checked=false;this.slice();
    const req=this.diffRequest=new AbortController();
    $('diff').textContent='取消计算';
    message('view-notice','正在计算两版实体的布尔差与交集…');
    try {
      const response=await fetch(this.path+'/difference/'+$('baseline').value,{signal:req.signal});
      const data=await response.json();
      if(!response.ok)throw new Error(data.detail || '版本对比失败。');
      if(req.signal.aborted)return;
      this.v.showDiff(data.regions);
      $('volumes').replaceChildren();
      for(const [key,label] of Object.entries({added:'新增',removed:'移除',common:'共有'})){
        row('volumes',label,number(data.regions[key].volume)+' mm³',colors[key]);
      }
      const changed=data.regions.added.volume+data.regions.removed.volume;
      $('only-changes').disabled=changed===0;
      $('regions').hidden=false;
      this.status.textContent=data.base+' → '+data.target;
      $('diff').textContent='退出对比';pressed($('diff'),true);
      message('view-notice');
      message('mode-hint',changed?'绿色新增 · 红色移除 · 灰色共有':'实体没有材料差异');
    } catch(e) {
      if(req.signal.aborted)return;
      this.endDiff();
      message('view-notice',e.message);
    }
  }
}
