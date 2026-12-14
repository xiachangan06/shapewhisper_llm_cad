import * as T from 'three';

// 顶点着色器对每个顶点运行。下面三行对应位置、法线和观察方向的变换。
// mvPosition = V·M·p，先从模型坐标到世界坐标，再到相机所在的观察空间。位置的齐次分量为 1，平移会生效。
// faceNormal 使用模型观察矩阵左上 3×3 部分的逆转置，保证非均匀缩放后法线仍垂直于表面。
// 相机在观察空间的原点，所以从表面点看向相机的向量是 0−mvPosition.xyz。
// gl_Position = P·V·M·p，得到齐次裁剪坐标。后面由 GPU 做裁剪、除以 w、视口映射和光栅化。
const vertexShader = `
  #include <clipping_planes_pars_vertex>
  varying vec3 faceNormal;
  varying vec3 viewPosition;
  void main() {
    vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
    faceNormal = normalMatrix * normal;
    viewPosition = -mvPosition.xyz;
    gl_Position = projectionMatrix * mvPosition;
    #include <clipping_planes_vertex>
  }
`;

// 光栅化将三角形覆盖的区域变为片元。varying 从顶点插值得到，uniform 在这次绘制中保持一致。
// 先将法线归一化为 N。点积的两个方向都要在同一坐标系中，所以光照方向 L 也转到观察空间。
//
// mode=2，法线颜色。将 N 转回世界空间，RGB=0.5·N+0.5，把每个分量从 [−1,1] 映射到 [0,1]。
// 平面朝上时 N=(0,0,1)，得到 (0.5,0.5,1)。绕模型转相机，同一块面的颜色保持稳定。
//
// mode=0，Lambert 漫反射。N·L 等于两方向夹角的余弦。正对光源时为 1，背光时截到 0。
// mode=1，Blinn-Phong 高光。透视下每个点看向相机的 V 不同，正交下 V 固定为观察空间的 +Z。
// H 是 L 与 V 的单位半程向量。N 越靠近 H，高光越亮。只在朝光的一侧计算高光。
// 调高 power，0.8 的 4 次方约 0.41，32 次方只剩约 0.0008，所以高光更集中。
// 最后的 linear 把底色、环境亮度 0.18、漫反射和白色高光合起来，再转换到输出颜色空间。
const fragmentShader = `
  #include <clipping_planes_pars_fragment>
  varying vec3 faceNormal;
  varying vec3 viewPosition;
  uniform vec3 lightDirection;
  uniform float intensity;
  uniform float power;
  uniform int mode;
  void main() {
    #include <clipping_planes_fragment>
    vec3 N = normalize(faceNormal);
    if (mode == 2) {
      // Transform the view-space normal back to world axes for stable RGB values.
      vec3 worldNormal = normalize(N * mat3(viewMatrix));
      gl_FragColor = vec4(0.5 * worldNormal + 0.5, 1.0);
      return;
    }
    if (!gl_FrontFacing) N = -N;
    vec3 L = normalize(mat3(viewMatrix) * lightDirection);
    vec3 V = isOrthographic ? vec3(0.,0.,1.) : normalize(viewPosition);
    float diffuse = max(dot(N, L), 0.);
    float specular = 0.;
    if (mode == 1 && diffuse > 0.) {
      vec3 H = normalize(L + V);
      specular = pow(max(dot(N,H),0.), power);
    }
    vec3 linear = vec3(0.085,0.36,0.34) * (0.18 + diffuse * intensity / 3.)
                + vec3(specular * intensity * 0.23);
    gl_FragColor = vec4(linear,1.);
    #include <colorspace_fragment>
  }
`;

// 「物理材质」使用 Three.js 内置材质。另三个选项使用上面的 GLSL，用 mode 选择片元颜色算法。
// clipping:true 配合两段着色器里的 clipping_planes 引用，让自定义着色也能跟随剖切平面。
export function surface(mode,light,power) {
  if(mode==='pbr') return new T.MeshStandardMaterial({
    color:0x57908c,roughness:0.57,metalness:0.18,side:T.DoubleSide
  });
  return new T.ShaderMaterial({
    vertexShader,fragmentShader,clipping:true,side:T.DoubleSide,
    uniforms:{
      lightDirection:{value:light.position},intensity:{value:light.intensity},
      power:{value:power},mode:{value:{lambert:0,blinn:1,normals:2}[mode]}
    }
  });
}
