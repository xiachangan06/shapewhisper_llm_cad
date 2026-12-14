import * as T from 'three';

// 网格面数和体积差。STL 加载后每三个顶点构成一个三角形，因此面数是 pos.count/3。
// CAD 体积来自后端实体，网格体积在浏览器独立计算。两者的差能反映曲面离散化的影响。
export function statistics(geometry, cadVolume, bytes) {
  const pos = geometry.attributes.position, center = geometry.boundingSphere.center;
  const a = new T.Vector3(), b = a.clone(), c = a.clone();
  let sum = 0;
  // 所有三角形共用一个参考点 O。取包围球中心，减少模型远离原点时大数相减的误差。
  // a、b、c 都是从 O 指向三角形顶点的向量，每个三角形和 O 构成一个四面体。
  for (let i=0; i<pos.count; i+=3) {
    a.fromBufferAttribute(pos,i).sub(center);
    b.fromBufferAttribute(pos,i+1).sub(center);
    c.fromBufferAttribute(pos,i+2).sub(center);
    // 混合积 a·(b×c) 是有向平行六面体体积。四面体底面积减半、高度因子为 1/3，合起来除以 6。
    // 保留正负号，才能让凹陷或孔洞对应的多余体积抵消。这里先累加，最后统一除以 6。
    sum += a.dot(b.cross(c));
  }
  // 前提是网格封闭且各面绕序一致。对每一项都取绝对值会破坏抵消关系。
  // 通孔板用内接多边形近似圆孔，孔偏小，板体积偏大，所以 error 为正（单位 mm³）。
  const volume = Math.abs(sum)/6;
  return {triangles:pos.count/3, bytes, volume, error:volume-cadVolume};
}

// 勾选「绘制面法线」时，从抽样三角形的重心画出一条垂直短线。
// 每隔若干个三角形取一个，最多画约 130 条，避免高精度模型上被线条遮住。
export function normalSegments(geometry, scale) {
  const pos = geometry.attributes.position;
  const vectors = [], a = new T.Vector3(), b = a.clone(), c = a.clone(), mid = a.clone();
  const stride = 3*Math.max(1,Math.ceil(pos.count/3/130));
  for(let i=0;i<pos.count;i+=stride) {
    a.fromBufferAttribute(pos,i);
    b.fromBufferAttribute(pos,i+1);
    c.fromBufferAttribute(pos,i+2);
    // 重心 G=(A+B+C)/3。两条边 AB、AC 的叉积按右手定则给出垂直方向，交换次序就会反向。
    // 归一化后只保留方向。线段从 G 画到 G+scale·N，各条法线不受三角形面积影响。
    mid.copy(a).add(b).add(c).divideScalar(3);
    const vector = b.sub(a).cross(c.sub(a)).normalize();
    vectors.push(mid.clone(), mid.addScaledVector(vector, scale).clone());
  }
  return new T.BufferGeometry().setFromPoints(vectors);
}

// 动态剖切分两部分。viewer.js 的 clip 隐藏平面一侧，这里计算切口边线和橙色填充。
// 例如沿 Y 轴设 y=0，截面在 XZ 平面内。求交时保留三维点，拼轮廓时只用 x、z 两个坐标。
export function section(geometry, axis, distance) {
  const [u,v] = ['x','y','z'].filter(k=>k!==axis);
  const pos = geometry.attributes.position;
  const eps = geometry.boundingSphere.radius * 1e-7;
  const nodes = new Map(), edges = [];
  // 相邻三角形各算一次同一条边的交点，浮点结果可能有微小差别。
  // 用与模型大小成比例的 eps 将二维点量化，同一格的点共用一个节点，adjacent 记录相邻节点。
  function point(p) {
    const key = Math.round(p[u]/eps)+','+Math.round(p[v]/eps);
    if(!nodes.has(key)) nodes.set(key,{p:new T.Vector2(p[u],p[v]), adjacent:new Set()});
    return nodes.get(key);
  }
  const vert = [new T.Vector3(),new T.Vector3(),new T.Vector3()];
  for(let i=0;i<pos.count;i+=3) {
    for(let j=0;j<3;j++) vert[j].fromBufferAttribute(pos,i+j);
    const cuts = [];
    for(let j=0;j<3;j++) {
      const a=vert[j], b=vert[(j+1)%3];
      // 第一步，逐边判断是否跨过切面。恰在平面上的端点统一分到大于等于的一侧。
      // 令交点 P=A+t(B−A)，代入 P[axis]=distance，解出 t，再用 lerp 求三维坐标。
      // 例如边的两个端点 y 为 −2 和 6，在 y=0 处的交点就位于从 A 到 B 的四分之一处。
      if ((a[axis]<distance)===(b[axis]<distance)) continue;
      cuts.push(a.clone().lerp(b,(distance-a[axis])/(b[axis]-a[axis])));
    }
    // 通常一刀切过三角形会得到两个交点。跳过退化点和重复线段，再把两端互相登记为邻居。
    if(cuts.length!==2) continue;
    const [a,b]=cuts.map(point);
    if(a===b || a.adjacent.has(b)) continue;
    edges.push(...cuts);
    a.adjacent.add(b); b.adjacent.add(a);
  }
  // 第二步，从一个节点沿相邻线段往前走。走过的边双向删除，回到起点就得到一个闭环。
  // 若中途断开，保留能画出的边线，跳过填充并返回空面积，避免把缺口当成完整截面。
  const rings=[];
  let valid=true;
  for(const start of nodes.values()) {
    if(!start.adjacent.size) continue;
    let a=start;
    const ring=[];
    do {
      ring.push(a.p);
      const b=a.adjacent.values().next().value;
      if(!b){valid=false;break;}
      a.adjacent.delete(b); b.adjacent.delete(a); a=b;
    } while(a!==start);
    if(a===start && ring.length>=3) rings.push({ring,area:Math.abs(T.ShapeUtils.area(ring))});
  }
  // 第三步，判断点 p 是否在某个环内。从 p 向右发水平射线，每穿过一次边界就切换内外状态。
  // 只有跨越射线高度、且交点在 p 右侧的边才计数。奇数次在内，偶数次在外。
  function contains(ring,p) {
    let inside=false;
    for(let i=0,j=ring.length-1;i<ring.length;j=i++) {
      const a=ring[i],b=ring[j];
      if((a.y>p.y)!==(b.y>p.y) && p.x<(b.x-a.x)*(p.y-a.y)/(b.y-a.y)+a.x) inside=!inside;
    }
    return inside;
  }
  // 大环排在前面，向前找第一个包含当前环的轮廓，就是最近的外层。
  // 从外向内依次是材料、孔、孔中岛。面积相应地加、减、再加，单位为 mm²。
  // 沿 Z 轴在板厚中间水平切通孔板，外矩形面积应扣掉中心孔，孔内保持空白。
  rings.sort((a,b)=>b.area-a.area);
  const faces=[];
  let area=0;
  for(const [index,loop] of rings.entries()) {
    let parent;
    for(let i=index-1;i>=0;i--) {
      if(contains(rings[i].ring,loop.ring[0])) {parent=rings[i];break;}
    }
    loop.holes=[];
    loop.inner=Boolean(parent && !parent.inner);
    if(loop.inner) parent.holes.push(loop.ring);
    area+=loop.inner?-loop.area:loop.area;
  }
  for(const {ring,holes,inner} of rings) {
    if(inner || !valid) continue;
    // 第四步，将外轮廓及其孔交给 Three.js 做二维三角剖分，返回的是顶点索引。
    // 把每个二维点缺失的那一维补回剖切位置，再按索引取点，就得到能在场景里绘制的截面。
    const triangles=T.ShapeUtils.triangulateShape(ring,holes);
    const points=[ring,...holes].flat().map(p=>{
      const xyz=new T.Vector3();
      xyz[u]=p.x;xyz[v]=p.y;xyz[axis]=distance;
      return xyz;
    });
    for(const tri of triangles) for(const i of tri) faces.push(points[i]);
  }
  return {edges,faces,area:valid?area:null};
}
