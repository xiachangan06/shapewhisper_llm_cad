import * as T from 'three';
import {OrbitControls} from './vendor/OrbitControls.js';
import {STLLoader} from './vendor/STLLoader.js';
import {statistics, normalSegments, section} from './geometry.js';
import {surface} from './shaders.js';
import {Ruler} from './ruler.js';

// 这些向量从模型中心指向相机，相机再看回中心。正视从 −Y 看 XZ，俯视从 +Z 看 XY，右视从 +X 看 YZ。
// 帽尖向 +X 偏移，正视能看清弯曲。切到右视后 X 方向被投影掉了。
const directions = {iso:[1.1,-1.5,1.2], front:[0,-1,0], top:[0,0,1], right:[1,0,0]};
export const colors = {added:'#079856',removed:'#e44835',common:'#a0adae'};
const el = id=>document.getElementById(id);

function release(object) {
  if(!object) return;
  object.removeFromParent();
  object.geometry.dispose();
  object.material.dispose();
}

export class Viewer {
  constructor(host) {
    this.host=host;
    this.scene=new T.Scene();
    const renderer=this.renderer=new T.WebGLRenderer({antialias:true,alpha:true});
    renderer.setPixelRatio(Math.min(window.devicePixelRatio,2));
    renderer.localClippingEnabled=true;
    host.appendChild(renderer.domElement);
    renderer.domElement.setAttribute('aria-label','三维模型画布');
    this.loader=new STLLoader();
    this.center=new T.Vector3();
    this.radius=100;
    this.ortho=false;
    this.quad=false;
    this.view='iso';
    this.regions=[];
    this.style={mode:'pbr',azimuth:-50,intensity:3,power:32,vectors:false};
    this.key=new T.DirectionalLight(0xffffff,3);
    const fill=new T.DirectionalLight(0xc9e2ef,1.6);
    fill.position.set(-300,200,200);
    this.scene.add(this.key,fill,new T.HemisphereLight(0xffffff,0x718379,2.5));
    this.ruler=new Ruler(this,el('markers'));
    this.grid=new T.GridHelper(1,20,0xb6cbc3,0xd5e0d9);
    this.grid.rotation.x=Math.PI/2;
    this.grid.material.transparent=true;
    this.grid.material.opacity=.55;
    this.scene.add(this.grid);
    this.sizeGrid(-1);
    this.resizeObserver=new ResizeObserver(()=>this.resize());
    this.resizeObserver.observe(host);
    this.resize();
    // 四格模式只允许左上角自由旋转缩放，三张工程视图的方向固定。四格都能做射线拾取。
    for(const type of ['pointerdown','wheel']) renderer.domElement.addEventListener(type,e=>{
      if(this.quad && (e.offsetX>this.w/2 || e.offsetY>this.h/2)) e.stopImmediatePropagation();
    },true);
  }

  sizeGrid(z) {
    this.grid.scale.setScalar(this.radius*4);
    this.grid.position.copy(this.center);
    this.grid.position.z=z-this.radius*.005;
  }
  resize() {
    this.w=Math.max(1,this.host.clientWidth);
    this.h=Math.max(1,this.host.clientHeight);
    this.renderer.setSize(this.w,this.h);
    this.frame(this.view);
  }
  // 正交相机用平行投影线，物体远近不改变投影尺寸。透视相机的投影线汇聚于视点，近大远小。
  // 用包围球半径决定取景范围，保留 14% 余量。窄窗口还要扩大垂直范围，保证水平方向能放下模型。
  makeCamera(view,ortho) {
    const aspect=this.w/this.h;
    const span=this.radius*1.14/Math.min(1,aspect);
    const camera=ortho?new T.OrthographicCamera(-span*aspect,span*aspect,span,-span):
      new T.PerspectiveCamera(36,aspect);
    // near 和 far 限制可见深度，随模型大小缩放。过近或过远的图元会被裁掉。
    camera.near=Math.max(this.radius/2000,.00001);
    camera.far=this.radius*200;
    // 透视的垂直视场为 36°，半角是 18°（π/10）。取水平和垂直方向中更小的半角。
    // 视线与包围球相切时 sin(半角)=半径/相机到球心的距离，据此反推相机应退多远。
    const halfAngle=Math.atan(Math.tan(Math.PI/10)*Math.min(1,aspect));
    const distance=ortho?this.radius*4:this.radius/Math.sin(halfAngle)*1.14;
    // 默认让 +Z 在屏幕上朝上。俯视时视线与 Z 轴平行，改用 +Y 作为屏幕上方来确定画面朝向。
    camera.up.set(...(view==='top'?[0,1,0]:[0,0,1]));
    camera.position.copy(this.center).addScaledVector(new T.Vector3(...directions[view]).normalize(),distance);
    camera.lookAt(this.center);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
    return camera;
  }
  frame(view='iso') {
    this.view=view;
    this.controls?.dispose();
    this.camera=this.makeCamera(view,this.ortho);
    const controls=this.controls=new OrbitControls(this.camera,this.renderer.domElement);
    controls.target.copy(this.center);
    controls.minDistance=this.radius*.08;
    controls.maxDistance=this.radius*40;
    controls.minZoom=.08;
    controls.maxZoom=120;
    controls.update();
    controls.addEventListener('change',()=>this.draw());
    const w=this.w/(this.quad?2:1), h=this.h/(this.quad?2:1);
    // 四张视图共用同一个场景。每格只记录相机及其屏幕矩形，ruler.js 拾取时也要用对应的相机。
    this.tiles=[{camera:this.camera,x:0,y:0,w,h}];
    if(this.quad) {
      this.tiles.push({camera:this.makeCamera('front',true),x:w,y:0,w,h},
        {camera:this.makeCamera('top',true),x:0,y:h,w,h},
        {camera:this.makeCamera('right',true),x:w,y:h,w,h});
    }
    el('quad-labels').hidden=!this.quad;
    this.draw();
  }
  reset() {this.frame('iso');}
  draw() {
    if(this.frameRequest) return;
    this.frameRequest=requestAnimationFrame(()=>{
      this.frameRequest=null;
      const r=this.renderer;
      // setViewport 把投影映射到当前小格，setScissor 限制清屏和绘制范围，避免覆盖之前的格子。
      // 页面用左上角作为原点，WebGL 用左下角，因此矩形底边的 y 坐标是总高度−顶部偏移−格子高度。
      r.setScissorTest(true);
      for(const {camera,x,y,w,h} of this.tiles) {
        r.setViewport(x,this.h-y-h,w,h);
        r.setScissor(x,this.h-y-h,w,h);
        this.grid.visible=camera===this.camera && this.view==='iso';
        r.render(this.scene,camera);
      }
      r.setScissorTest(false);
      this.ruler.draw();
    });
  }

  // 加载顺序为 STL 字节 → 三角网格 → 法线及包围体 → 体积统计 → 加到场景并赋予材质。
  // 后端传来的 volume 是 CAD 实体体积，用于和浏览器从三角网格独立算出的体积对照。
  async load(url,volume,preserve=false) {
    this.cancelLoad();
    const request=this.request=new AbortController();
    const response=await fetch(url,{signal:request.signal});
    if(!response.ok) throw new Error('模型文件读取失败，请检查精度设置。');
    const buffer=await response.arrayBuffer();
    if(request.signal.aborted) return false;
    const geometry=this.loader.parse(buffer);
    // 此处 STL 是非索引网格，每个三角形有三个独立顶点，重算法线时同一面三个顶点得到相同的面法线。
    // 包围盒提供各轴最小和最大坐标，限制剖切滑块。包围球给出旋转中心及自动取景所需的半径。
    geometry.computeVertexNormals();
    geometry.computeBoundingBox();
    geometry.computeBoundingSphere();
    this.stats=statistics(geometry,volume,buffer.byteLength);
    this.removeMesh();
    this.mesh=new T.Mesh(geometry);
    this.scene.add(this.mesh);
    this.shade();
    this.center.copy(geometry.boundingSphere.center);
    this.radius=Math.max(geometry.boundingSphere.radius,.001);
    this.sizeGrid(geometry.boundingBox.min.z);
    if(!preserve) this.frame(this.view);
    return true;
  }
  cancelLoad(){this.request?.abort();}
  removeMesh() {
    this.hideDiff();
    this.ruler.clear();
    this.clip(null);
    release(this.normals); this.normals=null;
    release(this.mesh); this.mesh=null;
  }
  clear() {
    this.cancelLoad(); this.removeMesh();
    this.center.set(0,0,0);this.radius=100;
    this.sizeGrid(-1);this.reset();
  }
  shade() {
    if(!this.mesh)return;
    const {mode,azimuth,power,intensity,vectors}=this.style;
    // 光源方位滑块使用度，三角函数使用弧度。改变 XY 方位、保持 Z 高度，光源绕模型转动。
    const angle=azimuth*Math.PI/180;
    this.key.position.set(Math.cos(angle),Math.sin(angle),1.18);
    this.key.intensity=intensity;
    const mat=surface(mode,this.key,power);
    mat.wireframe=!!this.wireframe;
    mat.clippingPlanes=this.plane?[this.plane]:[];
    this.mesh.material.dispose();
    this.mesh.material=mat;
    release(this.normals); this.normals=null;
    if(vectors) {
      const g=this.mesh.geometry;
      this.normals=new T.LineSegments(normalSegments(g,g.boundingSphere.radius*.08),
        new T.LineBasicMaterial({color:0xcc511a,clippingPlanes:mat.clippingPlanes}));
      this.scene.add(this.normals);
    }
    this.draw();
  }
  toggleWireframe() {
    this.wireframe=!this.wireframe;
    if(this.mesh)this.mesh.material.wireframe=this.wireframe;
    this.draw();
    return this.wireframe;
  }
  // 剖切滑块从 0 到 1 映射到当前轴的包围盒范围。中面取的是最小值和最大值的平均值。
  // 先清掉上一刀的轮廓和填充。移动切面只更新预览，原来的三角网格和 STEP 都还在。
  clip(axis,ratio,flip,cap) {
    release(this.rim); this.rim=null;
    release(this.cap); this.cap=null;
    this.plane=null;
    this.draw();
    if(!this.mesh)return;
    const g=this.mesh.geometry;
    const box=g.boundingBox;
    let distance;
    if(axis){
      distance=T.MathUtils.lerp(box.min[axis],box.max[axis],ratio);
      const n=new T.Vector3();
      n[axis]=flip?1:-1;
      // 平面方程 n·p+d=0。例如 n=(0,1,0)，切在 y=10，则 d=−10。翻转法向和常数会交换保留侧。
      this.plane=new T.Plane(n,-n[axis]*distance);
    }
    const planes=this.plane?[this.plane]:[];
    for(const obj of [this.mesh,this.normals]) {
      if(!obj) continue;
      if(obj.material.clippingPlanes?.length!==planes.length) obj.material.needsUpdate=true;
      obj.material.clippingPlanes=planes;
    }
    if(!axis)return;
    // GPU 裁剪只隐藏一侧。geometry.js 的 section 在 CPU 上另算交线和封口三角形，分别画边框和橙色面。
    const result=section(g,axis,distance);
    if(result.edges.length) {
      this.rim=new T.LineSegments(new T.BufferGeometry().setFromPoints(result.edges),
        new T.LineBasicMaterial({color:0xb54913}));
      this.scene.add(this.rim);
    }
    if(cap && result.faces.length) {
      this.cap=new T.Mesh(new T.BufferGeometry().setFromPoints(result.faces),
        new T.MeshBasicMaterial({color:0xf6aa4e,side:T.DoubleSide,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1}));
      this.scene.add(this.cap);
    }
    return {distance,area:result.area};
  }
  // 后端 analysis.py 已对两份 STEP 做了布尔运算。这里把每块结果作为独立网格放回同一坐标系。
  // 旧减新是红色移除区，新减旧是绿色新增区，交集半透明。隐藏原模型，避免它遮挡这些区域。
  showDiff(regions) {
    this.hideDiff();
    const bounds=new T.Box3();
    for(const [kind,region] of Object.entries(regions)) {
      if(!region.stl)continue;
      const bytes=Uint8Array.from(atob(region.stl),c=>c.charCodeAt(0));
      const g=this.loader.parse(bytes.buffer);
      g.computeBoundingBox();
      bounds.union(g.boundingBox);
      // 共有部分保留深度测试，但不写入深度缓冲，降低透明面遮挡后续图元的影响。
      const common=kind==='common';
      const material=new T.MeshStandardMaterial({color:colors[kind],side:T.DoubleSide,
        transparent:common,opacity:common ? .23 : 1,depthWrite:!common,roughness:.64});
      const mesh=new T.Mesh(g,material);
      mesh.name=kind;
      this.regions.push(mesh);
      this.scene.add(mesh);
    }
    this.mesh.visible=false;
    if(this.normals)this.normals.visible=false;
    bounds.getCenter(this.center);
    this.radius=bounds.getSize(new T.Vector3()).length()/2;
    this.sizeGrid(bounds.min.z);
    this.frame(this.view);
  }
  hideDiff() {
    if(!this.regions.length)return;
    this.regions.forEach(release);
    this.regions=[];
    if(this.mesh) {
      this.mesh.visible=true;
      if(this.normals)this.normals.visible=true;
      this.center.copy(this.mesh.geometry.boundingSphere.center);
      this.radius=this.mesh.geometry.boundingSphere.radius;
      this.sizeGrid(this.mesh.geometry.boundingBox.min.z);
      this.frame(this.view);
    }
  }
}
