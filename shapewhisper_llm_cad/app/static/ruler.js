import * as T from 'three';

// 正向投影负责画标记。世界坐标经相机投影后，画面内的 x、y 都在 [−1,1]。
// 再映射到当前小格的像素范围。屏幕 y 轴向下，所以这里用 1−v.y。
function screen(p,tile) {
  const v=p.clone().project(tile.camera);
  return new T.Vector2(tile.x+(v.x+1)*tile.w/2,tile.y+(1-v.y)*tile.h/2);
}

export class Ruler {
  constructor(viewer,svg) {
    this.viewer=viewer;
    this.svg=svg;
    this.enabled=false;
    this.snap=true;
    this.points=[];
    this.ray=new T.Raycaster();
    const canvas=viewer.renderer.domElement;
    let down;
    canvas.addEventListener('pointerdown',e=>{
      down=e.button===0 && e.isPrimary ? [e.clientX,e.clientY] : null;
    },true);
    canvas.addEventListener('pointerup',e=>{
      if(this.enabled && down && Math.hypot(e.clientX-down[0],e.clientY-down[1])<4){
        const box=canvas.getBoundingClientRect();
        this.pick(e.clientX-box.left,e.clientY-box.top);
      }
      down=null;
    },true);
  }
  clear(){
    this.points=[];
    this.svg.replaceChildren();
    this.changed?.(this.points);
  }
  // 拾取是从屏幕反推空间位置。同一像素可能对应很多深度，先确定一条射线，再由模型决定交点。
  pick(x,y) {
    const {mesh,tiles,plane,cap}=this.viewer;
    if(!mesh?.visible)return;
    const tile=tiles.find(t=>x>=t.x&&x<t.x+t.w&&y>=t.y&&y<t.y+t.h);
    if(!tile)return;
    // 先减掉当前小格的左上角坐标，再转换到标准化设备坐标 NDC。
    // 点任意小格的正中心都得到 (0,0)，左上角都是 (−1,1)，但各格使用的相机不同。
    const ndc=new T.Vector2(2*(x-tile.x)/tile.w-1,1-2*(y-tile.y)/tile.h);
    // Three.js 根据相机构造射线。透视射线从相机位置出发，正交射线起点随点击位置变化、方向平行。
    this.ray.setFromCamera(ndc,tile.camera);
    // 求交结果按距离从近到远排列。剖切只在渲染时隐藏一侧，拾取时还得主动排除被裁掉的点。
    // 如果有橙色封口，也允许点在截面上。−1e−6 给平面附近的浮点误差留出余量。
    const hit=this.ray.intersectObjects(cap?[mesh,cap]:[mesh],false)
      .find(h=>!plane || plane.distanceToPoint(h.point)>=-1e-6);
    if(!hit){this.changed?.(this.points,true);return;}
    let point=hit.point;
    if(this.snap) {
      // 吸附只检查命中三角形的三个顶点。先转世界坐标再投影，选离鼠标最近且距离小于 14 像素的点。
      // 14 是屏幕上的选点范围，单位为像素。最终测量用的是三维坐标，单位为毫米。
      let best=14;
      for(const index of [hit.face.a,hit.face.b,hit.face.c]) {
        const vertex=new T.Vector3().fromBufferAttribute(hit.object.geometry.attributes.position,index);
        vertex.applyMatrix4(hit.object.matrixWorld);
        if(plane && plane.distanceToPoint(vertex)<-1e-6)continue;
        const distance=screen(vertex,tile).distanceTo(new T.Vector2(x,y));
        if(distance<best){best=distance;point=vertex;}
      }
    }
    if(this.points.length===2)this.points=[];
    this.points.push(point);
    this.changed?.(this.points);
    this.draw();
  }
  draw(){
    this.svg.replaceChildren();
    if(!this.points.length)return;
    const make=(parent,tag,attrs)=>{
      const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
      for(const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
      parent.appendChild(node);
      return node;
    };
    // 相机转动时，三维测量点保持不动。每一格都重新投影同一对点，用 SVG 画出各自的标记和虚线。
    for(const tile of this.viewer.tiles) {
      const field=make(this.svg,'svg',{x:tile.x,y:tile.y,width:tile.w,height:tile.h,overflow:'hidden'});
      const points=this.points.map(p=>screen(p,tile).sub(new T.Vector2(tile.x,tile.y)));
      if(points.length===2) {
        const [a,b]=points;
        const mid=a.clone().lerp(b,.5);
        make(field,'line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,stroke:'#d75119','stroke-width':2,'stroke-dasharray':'5 3'});
        make(field,'rect',{x:mid.x-54,y:mid.y-30,width:108,height:24,rx:6,fill:'#153d38'});
        // distanceTo 计算空间直线距离 √(Δx²+Δy²+Δz²)。toFixed(3) 只控制显示位数。
        // 转动视角，屏幕上的虚线长度会变，毫米读数保持不变。孔边两点若不正对，量到的是弦长。
        make(field,'text',{x:mid.x,y:mid.y-14,'text-anchor':'middle',fill:'white','font-size':12})
          .textContent=this.points[0].distanceTo(this.points[1]).toFixed(3)+' mm';
      }
      for(const [i,p] of points.entries()) {
        make(field,'circle',{cx:p.x,cy:p.y,r:5,fill:'#e35a23',stroke:'#fff','stroke-width':2});
        make(field,'text',{x:p.x+8,y:p.y-5,fill:'#95340e','font-weight':'bold'}).textContent=i?'B':'A';
      }
    }
  }
}
