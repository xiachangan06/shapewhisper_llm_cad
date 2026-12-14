# 形语 CAD 2

用中文生成和修改参数化三维模型，在浏览器中检查几何尺寸、预览版本差异，并导出 STEP、STL 或 OBJ。后端使用 FastAPI、CadQuery 和 OpenCascade，前端使用 Three.js 和 WebGL。

## 本地运行

以 Windows 和 Python 3.11 为例，在项目根目录打开 PowerShell，在独立 Python 环境中运行以下命令。

```powershell
python -m pip install -r requirements-lock.txt
python demo_graphics.py
python run_app.py
```

打开 [本地工作台](http://127.0.0.1:8002/)。`demo_graphics.py` 会生成圣诞帽、中心通孔板和圆台收纳桶三个本地示例，每次运行都会新增三组会话。只需在首次体验时运行一次。查看已有模型、测量和对比版本均可离线使用。

默认监听本机 8002 端口。需要换端口时使用 `python run_app.py --port 8010`。也可以运行 `.\start_server.ps1` 在 Windows 上启动后台服务，默认使用当前环境中的 Python，可用 `-PythonPath` 指定解释器。日志保存在 `output/server/`。

## 可选的语言模型配置

使用自然语言创建或修改设计时，需要兼容 OpenAI 接口的模型服务。将 `.env.example` 复制为项目根目录下的 `.env`，填写 `LLM_API_KEY`、`LLM_BASE_URL` 和账号可用的 `LLM_MODEL`，然后重启服务。系统环境变量优先。界面的“检测连接”用于检查模型列表能否访问。

本地设置存放在 `.env`，对话、模型和版本保存在 `runs/`。这些内容包含用户数据，默认由 Git 忽略。

官方 DeepSeek 的 `deepseek-flash` 默认使用 JSON 输出并关闭思考模式。按修改方式、需求长度和关键词选择单次初始输出预算。参数修改为 2,048，简单模型为 8,192，中等模型为 16,384，复杂模型代码为 32,768 tokens。每次输出都受 `LLM_MAX_TOKENS` 限制，未配置时上限为 32,768。实际用量由模型服务返回，含输入和输出。

打开右侧“方案”或点击每条助手消息的明细按钮，可切换任务，查看输入、输出、各次预算使用率、修复提示与构建次数。历史任务只展示当时记录的数据。复杂任务先用 4,096 tokens 的初始输出预算规划参数与几何步骤，再按方案单独生成代码。对于水平圆截面放样，切换 XZ/YZ 并拖动滑块可检查规划截面的中心与半径。代码可能重新插值，请在“测量”与“剖切”中核实成品。仅修改参数时复用已有代码。

默认允许两次修复，所有阶段共享。直接生成最多调用三次，分阶段最多四次。若模型明确返回截断且还有预算，输出额度最多翻倍重试一次。重复的同类同内容错误提前停止，网络与鉴权错误不自动重试。建模代码保留唯一顶层入口 `build(params)`，支持在入口内部定义普通辅助函数、列表 `append` 和 `cq.Solid.makeLoft(wires, ruled=False)`。

## 图形工具示例

1. 从顶部选择“中心通孔板 · 网格与测量”，确认查看 v0002。点“网格”拖动滑块，按“线框”观察圆孔轮廓。默认角度容差为 0.1 rad，520 面，体积差约 +1.302 mm³。调到 0.05 rad 后为 1,024 面，体积差约 +0.326 mm³。使用“下载此精度 STL”保存新网格。底部导出区始终对应已保存的原始快照。
2. 点“着色”，依次体验 PBR、Lambert、Blinn-Phong 和法线 RGB。拖动光源方位或高光指数，勾选“绘制面法线”观察方向。线框按钮独立于着色模式。法线线段按三角形数量抽样。
3. 点“视图”，在透视和正交间切换。三视图模式左上角可旋转，其余三格分别固定为正视、俯视和右视。点“俯视”切成单幅正交图，点“测量”后依次选择两个板角。可吸附到命中三角形附近的顶点。画面与面板显示空间距离，第三次点击重新选点。点“复位视角”返回单幅透视图。
4. 点“剖切”，选择 Y 方向并回到中面，可见断开的两段板材，网格截面积约 1,000 mm²。切到 Z 方向，检查圆孔保持中空，面积约 9,285.971 mm²。滑块可移动截面，“翻转保留侧”能从另一边观察。
5. 点“对比”，以 v0001 为基准，当前查看 v0002，计算差异并勾选“仅显示变化区域”。红色圆环表示孔径从 12 增至 20 mm 时移除的 2,010.619 mm³ 材料。灰色代表共有部分。比较使用各版本原有的世界坐标，不执行自动对齐。
6. 切到“圆台收纳桶 · 剖切与对比”。Y 向中面可查看桶底和内壁。比较 v0001 和 v0002 时，侧壁径向厚度从 3 增至 5 mm，新增区域显示为绿色，约 412,412.576 mm³。
7. 选“圣诞帽 · 完整球顶（本地示例）”，切到正视图。检查球顶在 Z=190 mm 以下仍有弧面，帽檐到顶点共 208 mm。CadQuery 2.8 的 `Solid.makeSphere` 默认只创建上半球。本例用 `Workplane.sphere` 创建整球，再与帽身合并。

切换版本会清除测量和剖切，恢复默认精度。比较使用 STEP 布尔运算和单独的显示网格，进入比较会关闭剖切。选择网格、着色、剖切或测量会退出比较。历史版本的下载和比较以当前查看的快照为准，只有“恢复此版本”才改变生效版本。

## 实现与精度

| 源文件 | 作用 |
|---|---|
| app/analysis.py | 读取已发布的 STEP，使用 CadQuery / OpenCASCADE 重新剖分、求交及双向布尔差，核对体积并缓存结果 |
| app/static/geometry.js | 累加有向四面体体积，计算面法线，处理三角形与平面相交、闭环和孔洞 |
| app/static/shaders.js | 自定义 GLSL 顶点、片元程序，漫反射、高光和世界法线着色 |
| app/static/viewer.js | 透视与正交相机、分区渲染、剖面填充及差异网格 |
| app/static/ruler.js | Raycaster 射线拾取、屏幕空间吸附与三维测距标注 |
| app/static/lab.js | 右侧工具面板、视图和版本联动 |

三角网格测量、截面面积和体积均受剖分精度影响。网格体积计算以闭合且朝向一致的三角网格为前提。切面经过退化边或遇到开放网格时可能无法闭合，此时仅显示可提取的轮廓。比较的体积读自实体布尔结果。复杂实体首次比较或首次读取几何内核需要等待。

## 测试

在同一 Python 环境中运行离线测试。

```powershell
python -m pytest -q
python smoke_cad.py
python evaluation/check_plate.py --step output/smoke/plate.step --diameter 12
```

`evaluation/cases.json` 提供手动测试场景，`evaluation/results-template.csv` 是空白记录模板。

可选的浏览器检查需要 Node.js、Chrome 和运行在 8002 端口的工作台。先运行一次 `python demo_graphics.py` 创建示例，再从项目根目录执行以下命令。

```powershell
npm install --no-save --package-lock=false playwright-core
node tools/check_web.cjs
node tools/check_graphics.cjs
```

以上检查不需要真实模型请求。`python smoke_api.py` 和 `node tools/check_web.cjs --live` 会调用在本地配置的模型服务。浏览器检查产生的截图、报告分别保存在 `output/` 和 `reports/`。

## 第三方依赖

仓库中包含 Three.js、OrbitControls 和 STLLoader，版本及校验值见 [manifest.json](app/static/vendor/manifest.json)，授权说明见 [Three.js MIT License](app/static/vendor/LICENSE-three.txt)。
