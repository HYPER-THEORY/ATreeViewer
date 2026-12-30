# ATreeViewer 架构

`docs/CONTRACT.md` 中的接口契约具有约束力；本文档解释代码为何按当前方式拆分，接
缝又在哪里。

## 1. 分层

    cli/            headless facade, JSON line protocol            (dev4)
      |
    ui/             Qt widgets: docks, graph, editor, viewport     (dev3)
      |
    render/         wgpu device, buffers, passes, channels         (dev2)
      |
    core/           .atree parsing, decoding, data model, camera   (dev1)

依赖只能向下。`core` 只导入 numpy 和标准库，别无其他：没有 Qt，没有 wgpu，没有
rendercanvas，也从不引用任何 GUI 概念。正因如此，CLI 才能在无窗口的进程里跑完加
载、解码和相机更新的全流程，`tests/test_core_format.py` 也才能在数秒内运行。

`ui` 可以持有 `render` 对象并调用 `core`。`render` 使用 `core` 的类型
（`Geometry`、`AtreeResource`、`MaterialTable`），但不得导入 `ui`。`cli` 是唯一
能构造 QApplication 的地方，且仅限 GUI 启动路径。

`render` 内部还有一条接缝值得点名，因为它决定了抗锯齿能出现在哪一侧：探测设备允许几档采样
的工作放在 `device.py`（`msaa_sample_count`），决定用几档并建靶的工作放在 `renderer.py`，
`ui` 不参与采样数。探测不进 `renderer.py`，是因为 CLI 在构造 `ViewerRenderer` 之前就要经
`describe()` 报出这台设备的能力与回落原因（`atreeviewer/cli/controller.py` 的取设备路径就
是这个顺序）；采样数不下沉到 `ui`，是因为离屏回读必须与窗口共用同一条解析目标 -- 本仓库每
一条像素证据都取自回读这一侧（`docs/CONTRACT.md` 10.98）。

## 2. 核心模块

    container.py   bytes to arrays
    decode.py      arrays to numbers
    model.py       numbers to meaning
    resource.py    the object that ties them together and caches
    materials.py   viewer state that is not in the file
    camera.py      interaction state that is not in the file
    errors.py      the exception vocabulary

`container.py` 管文件：168 byte 的头部 dtype（最后四个字节是一段没有文档含义的未
使用尾部）、十一个元素大小、数组表、lz4 成帧、带步长的属性 dtype。载荷是十一个数
组，按 `container.py:ARRAY_NAMES` `:62` 的顺序排列；元素大小取自
`container.py:ARRAY_ELEMENT_SIZES` `:85` --
`(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)`：材质名称 1、实例 52、节点 76、体素表
示索引 4、表示 56、材质范围 12、解码信息 64、网格位置 12、网格索引 4、砖块 20、
属性 1。其中两项容易读错：网格位置的条目按顶点计数，每个顶点 12 bytes；属性的条
目按字节计数。头部校验完就直接交回 numpy 视图，从不解释位域。

只读取一个版本：`container.py:SUPPORTED_FORMAT_VERSIONS` `:38` 存着 `(5,)`，随附
读取器在 `cli/_fallback.py` 里另留了一份副本。资产带的版本只要不是这一个，一律拒
绝，不做降级：没有兼容性分支，也没有任何东西能把旧文件变成当前文件。拒绝时会报出
两个数字（`container.py:validate` `:325-336`），因此不会把过期资产错认成截断的头
部。头部形状同样不是判别依据：十一个计数加一张固定的元素大小表，足以描述一个当前
构建并不读取的载荷，所以版本字段是唯一一道门禁（gate），`docs/FORMAT.md` 则是这
张表的字节级权威。

`decode.py` 管数学：位反转的砖块掩码、19 bit 的有符号原点、八面体法线与切线、UV
反量化、RGBA 归一化、体素中心、材质范围展开。每个函数进出的都是 numpy 数组，没有
一个在 Python 里迭代。`decode.py` 对文件和层次结构一无所知，也正因如此，才能拿手
工计算的位模式来测试。

`model.py` 管树：哪个节点是叶节点、一个节点携带哪些表示、某个表示处在哪个空间，
其余一切都在 `Geometry` 和 `RepresentationId` 类型里传递。这次遍历能做出哪些假
设，全由三条规则决定。归属方只来自节点表 -- `voxelIndexOffset` 和
`voxelIndexCount`、`instanceIndex` 和 `meshRepresentationIndex` -- 绝不来自索引
数组的形状：260 个叶节点共享一条 LOD 层级，这条层级描述的是源网格，不是节点
（`docs/CONTRACT.md` 10.85）。节点列表就是存储顺序，最细的体素在前，网格追加在最
后，因此列表两端都不携带含义（`docs/CONTRACT.md` 10.79）。LOD 层级的两端经
`finest_voxel` 和 `coarsest_voxel` 读出，读的是 `lod_error` 值，并列时取最小的
LOD 索引；这两处正是唯一能挑选表示的地方（`docs/CONTRACT.md` 10.80、10.81）。

`resource.py` 是门面：负责加载；让载荷缓冲区一直存活，以此保证视图有效；
`HierarchyIndex` 只构建一次；每个表示缓存一个已解码的 `Geometry`。

之所以要设这两个辅助模块，是因为文件格式回答不了它们的问题：`materials.py` 存放
材质编辑器编辑的纹理与 alpha clip 状态，`camera.py` 存放视口需要的轨道状态。两者
都是纯 numpy、纯 python，无需窗口即可测试，CLI 也能直接复用。

## 3. 加载路径

    AtreeResource.load(path)
      -> container.read_container      header parse, validate, lz4 decode
      -> container.array_views         eleven zero copy numpy views
      -> container.split_material_names
      -> model.HierarchyIndex          one vectorized pass over nodes and representations

在正式版资产上实测，取 10 次中的最优值：D 文件 0.007 s（载荷 8179312 bytes），A
文件 0.054 s（71976932 bytes）。加载期间没有任何东西复制元素数据，成本只有一次解
压缩加几百万次 numpy 操作。

## 4. 解码路径

    AtreeResource.geometry(representation_index)
      -> the representation row's type decides mesh or voxel (0 mesh, 1 voxel)
      -> positions and indices sliced from mesh_positions / mesh_indices
      -> container.attribute_dtype builds the strided record view of the
         attribute stream, decode.decode_attributes splits it into channels
      -> brick fields expand to voxel centers and per voxel brick index
      -> result is cached per representation

网格顶点和体素读取同一条属性流：一行的 `attribute_offset` 和 `attribute_stride`
负责定位这一行的记录，砖块的 `vertex_offset` 则从所属行的第一个体素起算，因此
`attribute_offset + vertex_offset * attribute_stride` 就是字节地址。记录格式固
定：4 bytes 的八面体法线（2 payload bytes 加 2 zero pad）；头部设了
`has_tangents` 才有 4 bytes 的切线；一定有 4 bytes 的 RGBA8 颜色；再加
`num_tex_coords` 对 `u16` -- 合计
`4 + (4 if has_tangents) + 4 + 4 * num_tex_coords`。`has_vertex_colors` 只用来区
分：这些颜色字节携带的是数据，还是无颜色输入时写入的白色；字段本身从不省略。正因
属性流只有这一条，叶节点携带的 LOD 层级和内部节点携带的代理体素才能在一次调用里
解码完毕。在正式版资产上，表的形状是固定的：每个内部节点恰好携带一个体素表示，每
个叶节点携带所在部件完整的五到九级 LOD 层级，两组从不重叠；每个网格表示都属于一
个独立部件，这个部件由许多叶节点共享 -- 资产 A 里，1181 个叶节点槽位共引用 7 个
网格行，另有 1235 个体素行。层化还依赖另外两处读取：`instance_index` 不是节点索
引；头部的 `mesh_bounds_min` / `mesh_bounds_max` 等于根节点的边界，`mesh_sphere`
却不等于根节点的 `lod_sphere`。

解码按表示惰性完成，这正是交互式查看器需要的：选中一个节点的代价只是一个表示，而
不是整个文件。缓存对重复调用返回同一个对象，`render.GeometryCache` 因此能按标识
给 GPU 缓冲区建键。实测：解码 D 的全部 167 个体素表示（200328 个体素）耗时 0.066
s，解码 A 的全部 7 个网格表示（1916371 个三角形）耗时 0.145 s，解码 A 的 1235
个体素表示（1577827 个体素）耗时 0.53 s。

载荷在资源内部保持存活，因此一个 `Geometry` 不会比它依赖的任何东西活得更久；但
`positions` 和 `indices` 是副本，调用方在资源丢弃后仍可继续持有。

## 5. 空间不变式

`Geometry.space` 和资源的空间查找固化了查看器最重要的那条规则，详见
`docs/FORMAT.md` 第 6 节：叶节点的网格和它所属实例的体素层级都使用局部空间，内部
节点的代理体素使用装配空间。`transformed_positions(node, representation_index)`
套用这条规则；渲染器正是用单位模型矩阵绘制这些位置，或只对局部空间的行上传
`node_transform(node)`。搞错这一点，某个代理体素就会被按它汇总的那个组的实例数各
渲染一次。

两种拼写就是这条规则，因此取值是硬性锁定的，不做默认：有效值是 `"local"` 和
`"assembly"`，其他取值一律抛异常（`docs/CONTRACT.md` 10.86）。现在的代码就是这
样：`render/geometry.py:91-93` 是槽位表，`normalize_draw_space`（`:842-858`）碰
到表外的记号就拒绝，报
`draw space %r is not one of %s, so it has no lane 21 value and no transform rule`
；`core/resource.py:representation_space` 从节点表查询归属方的空间。同级函数
`model.py:space_name`（`:631`）同样拒绝；出于同一原因，这里早已拒绝猜测空间名 --
拼错的空间再也不可能按一条规则摆放顶点、按另一条规则上报。

## 6. 错误模型

错误类型有三个，抛出的消息全是单行 ASCII：基类是 `AtreeError`，读不懂的文件或参
数抛 `AtreeFormatError`，打不开的路径抛 `AtreeIoError`。每一层*读取文件*的代码都
按这套词汇抛异常，所以 CLI 外层结构（envelope）的 `err` 字段能逐字承载
`str(exc)`，换行也不会破坏 JSON 行协议。

上传路径是例外，这里先说清楚，免得等到失败才发现：
`render/geometry.py:GeometryUploadError` 定义的是
`GeometryUploadError(RuntimeError)`，遇到打包不了的记录就抛。这个类不是
`AtreeError`，外层结构却照样把它打印出来 -- 因为协议真正在意的规则是单行 ASCII，
不是类名。10.86 的空间拒绝有意复用这个现成的上传错误，而不是另建一个核心类型，所
以空间字符串写错时，那条报错读起来就像其他任何一次上传被拒。

## 7. 依赖引导

`atreeviewer/_deps.py` 要替我们定位两样仓库不会自动放进路径的东西：被 gitignore
掉的 `assets/` 目录，还有仓库根 `cache/pydeps` 里的 lz4 wheel。
`_deps.ensure_lz4()` 先把候选目录插进 `sys.path`，再惰性导入这个模块；整个代码库
只有这一处导入 lz4。`container.py` 把这个调用挪进 `decompress_payload` 内部，所
以环境缺少 lz4 时，导入 `atreeviewer.core` 依然能成功；要等到真的打开压缩文件，
失败才显现出来。`_deps.py` 之外，任何东西都不许硬编码资源或依赖的绝对路径。

资产扫描刻意只深入一层目录：`find_assets` 在 `assets/yoshino_cherry_01` 这一层里
对 `ASSET_GLOB = "*.atree"` 做 glob（`resource.py:ASSET_GLOB`、`find_assets`）。
这个目录顶层的四个正式版文件 -- 从 `Tree_Yoshino_Cherry_01_A` 到 `_D`，全都带着
容器版本 2 和格式版本 5 -- 就是一个测试、一次测试框架调用或一个像素基线能碰到的
全部文件。任何套件、测试框架入口或基线都不会走查资产文件夹的子目录。

## 8. 测试策略

`tests/test_core_format.py` 基于 unittest，不需要 pytest 就能运行，用时不到七
秒。这个文件补上四项纯函数单元测试覆盖不到的内容：对照文档表格算出的真实头部偏
移、正式版资产的结构不变式、已解码通道的数值是否合理，还有损坏文件的失败路径。一
份手写的 C++ `packBrick` 位移副本还把砖块的位布局硬性锁定，所以就算每个资产碰巧
都对得上，只要解码器偏离了构建器，这处偏离也会暴露出来。

`tests/test_static_rules.py` 守着一条规则：哪怕没有任何数据能违反它，也照样要为
它付出代价。这个文件从 `test_cli_end_to_end.py` 读出需求矩阵，从 `README.md` 读
出已发布的表格，把每个 CLI 可见的取值全集锁定到归属模块，同时也是那些源码形态检
查的落脚处 -- 包括 `docs/CONTRACT.md` 10.81 要求的禁令：不许按位置挑选表示。合成
fixture 缓存在 `cache/selftest/synth` 下，不管缓存和写入器是否还一致，缓存文件
一律复用（`harness.py:synthetic_assets` `:179`）。所以格式变更之后，`--refresh`
是正确性步骤，不是速度步骤：fixture 比自己的写入器更旧时，现象和读取器回归一模一
样。

## 9. ARP 接在出货路径的哪一处

`render/advrender/` 是实验性的 Advanced Render Pipeline（ARP），它是一条旁路：一
帧走 ARP 还是走出货路径，只由 `renderer.py:_render` `:4064` 里的一次判断决定。判
断的位次是被算过的 -- `_render` 先把帧级计数器清完（`:4081-4096`），再读
`self._arp_enabled`（`:4097`），命中就把整帧交给 `renderer.py:_render_arp`
`:3683` 并当场 `return`（`:4114`）。

两条路径对同一帧互斥，证据写在编码器的标签上：`_render_arp` 开的是
`atree-arp-frame`（`:3706`），而出货编码器 `atree-frame` 到 `:4120` 才被建立，一
个 ARP 帧根本不会走到那一行。`tools/gpu_frame_time.py:ARP_FRAME_ENCODER` `:443`
因此按标签、而不是按 `stats()["arp"]["enabled"]` 判定一帧走的哪条路 -- 一个相信
了自己开关的会话，在 ARP 模块缺失或上一帧 ARP 失败而回落之后，那个字段照样回答
`True`。

分叉必须在清零之后而不是之前，理由写在分支自己的注释里（`:4106-4111`）：这一支跳
过的行正是每帧状态 -- `_voxel_fallback_ranges`、witness 那一对、三个高亮计数、
`_last_gpu_wait_ms`、`_frame_notes` 和光栅器的帧报告 -- 一个提前 `return` 的 ARP
帧若把分叉挪到重置之上，就会拿上一张出货帧的数字汇报一次它从没做过的测量。这条顺
序由 `tests/test_advrender_parity.py:ArpFrameOrderPinTest` `:228` 从语法树上读出
来钉住，挪动一次重置就是一红。

降级也在这处收口。`renderer.py:_ensure_arp` `:3272` 是唯一构造 ARP 对象的地方，
它建不出来时返回 `None`，本帧仍由出货路径绘制，`_arp_frame_notes` 留下一句
`arp is on but unavailable (%s), so the shipped path drew this frame`
（`:4117-4119`）；一帧真的跑坏了也是同一条路：`_render_arp` 把异常帧和跑完了却没
画出新东西的帧都按一次 strike 处理（`:3746-3752`），释放 ARP 资源、置
`_arp_failed`、回 `_render` 重画，于是坏掉的旁路代价是一帧，不是一个视口。

## 10. advrender 的模块分工

14 个文件各管一段：模块文档的第一行写的是职责，dev 段也大多写在同一行，只有
`stages.py` 没有（它是装配点，不属某一段）。分工的依据是*谁能不碰设备就跑*，不
是*谁长得像哪一遍*：

    __init__.py   包契约与 ARP ABI 版本（dev1）
    params.py     50 个参数、10 个分组、默认值与区间（dev1）
    abi.py        表里的值 -> arp_abi.wgsl 声明的字节（dev1）
    ids.py        可见性 texel 的四个字与共享的采样序列（dev1）
    loader.py     ARP 自己的 WGSL 读取、拼装与模块缓存（dev1）
    sources.py    渲染器已解析的绘制记录 -> 一套合并绘制集（dev2）
    raster.py     visibility、ground、shading 三个光栅遍（dev3）
    shadow.py     阴影图：光体积、按贴图纹素计的深度 bias、滤波、VSM 模糊（dev4）
    hiz.py        min-max Hi-Z 金字塔与它的 CPU 镜像（dev4）
    ao.py         GTAO、接触阴影 march、DFAO 距离体积（dev2）
    post.py       composite、TAA、SMAA 回落、色调映射（dev5）
    context.py    ARP 的靶池与每帧上下文（dev6）
    pipeline.py   遍序、开关路由、失败策略与上报（dev6）
    stages.py     哪个对象注册在哪个遍槽位上（装配）

依赖方向是硬性的。`render/advrender/params.py` 运行时只导入 `__future__`
（`:30`），`advrender/abi.py` 只加 `struct`（`:43-45`），`advrender/ids.py` 再加
`math`，`advrender/stages.py` 只有 `importlib`、`inspect` 与 `typing`
（`:71-73`）。设备对象出现在 `sources`、`raster`、`shadow`、`hiz`、`ao`、
`post`、`context`、`pipeline`，以及两个不属任何一遍的模块里：`advrender/loader.py:371`
的 `module_for` 按设备缓存编译出来的 shader module（`device.create_shader_module`，
`:389`），`advrender/stages.py:731` 的 `build_stages` 没有设备就直接抛（`:742`）。剩下
三个不碰设备的正是那条划分标准本身：`params.py`、`abi.py`、`ids.py`；`stages.py` 虽然接
设备，也不因此需要一块 GPU——它要的是一个能把阶段类构造起来的对象，装配表本身照样能在
无设备的树上读。整个包没有一处 Qt。`advrender/pipeline.py`
的模块文档末尾逐条列出它刻意不导入的东西：`ui`（分层）、`core`（包契约）、
`channels` 与 `debug_overlay`（ARP 没有的两个特性）、以及 `device` -- ARP 是单采
样，不该成为第二个探测 MSAA、并可能跟那一份缓存答案不一致的人。整个包伸手进
`core` 的只有 `advrender/ao.py` 与 `advrender/post.py` 两个模块，取的都是
`core.errors.single_line_ascii`，也就是第 6 节那套单行 ASCII 词汇。

`params.py` 的纯 Python 是刻意选的，理由写在它的模块文档里：面板
（`ui/advanced_render.py:arp_params` `:374`）、CLI 的 `arp` 动词
（`cli/controller.py:HeadlessController.arp_keys` `:2850`）和打包器 `abi.py` 读
的是同一张表，这张表必须在没有 GPU 也没有 GUI 的机器上照样能回答。每个键名因此只
在这里写一次，连同默认值、区间与含义：面板从表里派生控件，控制器从表里派生会话状
态，两边都发明不出一个跟对方不一致的默认值。"含义"在表里是两份文字而不是一份，两份
都上屏、各走各的出口：`ArpParam.description` 由 CLI 的 `arp <key>` 逐字发出并被 README 引用，
`ArpParam.hint` 才是面板每行 tooltip 排在门禁句子后面的那半句——`advanced_render.row_sentence`
只读 `hint`，没有 `hint` 的行退回自己的 label，绝不退回去切 `description`（50 条出货描述里 47 条超过
80 字符，最长的那条 2817）。名字列的长度是表里的常量 `params.LABEL_LIMIT`（22 字符），像素宽是
`advanced_render.ROW_LABEL_W`（150 px），`tools/arp_ui_shot.py` 的 manifest 把它记作
`name_label_width` 150。面板也不再往布局里写自己的说明：`INERT_NOTES` 的两段、`MASTER_OFF_NOTE`
那条整板汇总与 `enable` 拧开后的 `arpQuietNote` 都已从 `advanced_render.py` 删净，一个原因只写在
它所解释的那一行上——探针实测活面板 0 个可见散文 QLabel、0 个 `arpRule_` 框、192 条 tooltip 一条
都不越过 `params.HINT_LIMIT`（最长 69 字符），这是 CONTRACT.md 10.113 第一节立的规矩。
取值同理：存储、`params.format_value` 与手册列出的都是小写 token（`pcf`、`pcss`、`vsm`、`aces`），
面板的组合框把它们显示成大写缩写（`PCF`、`PCSS`、`VSM`），而 `setItemData` 存的仍是原 token——
显示走 `arp_strings.display_token`，`tools/arp_ui_shot.py --popups` 在 420 宽上拍到的 `shadow.mode`
列表就是 `PCF / PCSS / VSM`，显示层不是第三个权威，它只是不换存储。
协议侧的那份副本也被钉住了 --
`cli/protocol.py:ARP_KEYS` `:117` 是 `arp` 动词的文法，存在的理由是渲染层缺失时
`arp` 与 `help arp` 仍要能答，而
`tests/test_static_rules.py:OwnershipBoundaryTest` 的
`test_the_protocol_arp_keys_equal_the_parameter_table`（`:1198`）逐键比对它与
`params.ARP_PARAM_NAMES`（`:785`）。

## 11. 着色器各自独立

出货遍编译的是 `mesh.wgsl`、`voxel.wgsl`、`voxel_compute.wgsl`、
`voxel_resolve.wgsl`、`background.wgsl`、`debug.wgsl` 与 `highlight.wgsl`；ARP
的 13 个文件全部带 `arp_` 前缀，两边没有一个遍共用同一个入口文件。ARP 也不走出货
路径那个读取器：`renderer.py:read_shader` 无条件把 `common.wgsl` 拼在最前面，而
ARP 需要 `arp_abi.wgsl` 排在最前，所以它有自己的 `advrender/loader.py` --
`read_arp_source`（`:322`）按 `arp_abi` → 调用方给的每个 include → body 的顺序拼
装，`module_for`（`:371`）编译并按设备缓存，标签是 `_module_label`（`:359`）给出
的 `atree-arp-<name>`。`read_shader` 与 `common_source` 这两个名字在 `advrender`
的源码里一次都没被调用过，只出现在 `advrender/loader.py` 的模块文档里。

`common.wgsl` 是唯一跨管线的文本，它进来的身份是普通 include，范围被
`loader.check_library_text`（`:280`）框死：被包含的文件只要有一行声明以
`@group(`/`@binding(`（`loader.py:BINDING_DIRECTIVES` `:92`）开头，或以
`@compute`/`@fragment`/`@vertex`（`ENTRY_DIRECTIVES` `:85`）开头，就直接拒绝，所
以 ARP 能共享的只有不占绑定槽、也不设入口点的东西。判据看的是声明行的开头，而且声明之前先剥注释：`declaration_lines`（`:255`）走
`_without_comments`（`:220`），`binding_lines`（`:273`）再按那两张名单的前缀筛。所以
`common.wgsl` 那 868 行里 16 条含 `@` 的行照样合法：其中七条（`:5`、`:12-17`）是文档
注释，剥掉就不参与判定，剩下九条（`:205-213`）是 vertex 输出 struct 里的成员标注，而
`@location`/`@builtin` 两个前缀本就不在 `BINDING_DIRECTIVES` 与 `ENTRY_DIRECTIVES`
上——`BINDING_DIRECTIVES` 上方那段注释数的也是这九条标注，不是含 `@` 的行数。三处调用点分别是 `advrender/ao.py:AO_INCLUDES` `:93`、
`advrender/post.py:POST_INCLUDES` `:90` 与
`advrender/raster.py:ArpShadeStage.INCLUDES` `:1326`。

这条隔离换来的是一句可以照着改代码的保证：动一个出货遍的着色器不会动一帧 ARP 的
画面，动一个 `arp_*.wgsl` 也不会动出货像素，因为两边拼进 shader module 的文本没
有交集（那些无绑定的纯函数除外）。同一意图还有三处落地：
`render/__init__.py:ABI_VERSION` `:40` 记的是 `FrameUniform`/`DrawParams`，ARP
改动不推它，ARP 自己那一版在 `advrender/__init__.py:ARP_ABI_VERSION` `:55`；
`renderer.py:ARP_TARGET_SAMPLES` `:187` 把 ARP 钉在单采样，出货路径的 4x MSAA 与
它无关；ARP 也不沿用出货的绑定约定 -- `arp_abi.wgsl` 是它自己的 include，而不是
那套 group 0/1/2。

## 12. 总开关与它承诺的字节

`arp enable off` 是那条总开关：
`cli/controller.py:HeadlessController.ARP_SWITCH_KEY` `:2831` 把它接到
`renderer.py:set_arp_enabled` `:3100`。它要满足的不止是关掉之后画面还得对，而是
`docs/CONTRACT.md` 10.101 那句更强的话：没人要这条旁路的时候，出货路径逐字节等于
ARP 出现之前的那条路径：同样的设备操作、同样的帧摘要、同样的像素。

这个承诺在代码侧是结构性的。`renderer.py` 顶层一次都不导入 `advrender`：伸手进去
的三处都在函数体里 -- `arp_params_module` `:342`、`_ensure_arp` 取模块的那一次
（`:3289`）与取装配的那一次（`:3358`） -- 后两处又只被 ARP 分支调用，所以一个没
用 ARP 的进程从不加载那条管线。`_arp_note_lane`（`:4052`）在会话从没跑过 ARP 帧
时返回 `None` 而不是空列表；`_arp_section`（`:3891`）给一个关闭会话的是一块两个
flag 都为假、reason 为空串的结构；而没被问过的车道与测出是关的车道是两件事，前者
不许写成零。

钉住它的是 `tests/test_advrender_parity.py`：三道 CPU 侧守卫加一道帧应答守卫 --
惰性导入（`ArpInertImportTest` `:151`）、帧顺序（`ArpFrameOrderPinTest`
`:228`）、224 字节 `FrameUniform` 里 36..47 那 12 条保留通道只在 light 键离开默
认值时才填（`ArpInertUniformTest` `:329`、`ArpInertSeamTest` `:399`）、以及同一
次会话里 `arp enable` / `arp enable off` 往返前后的像素摘要与整块 measured 字段
不变（`ArpInertFrameDigestTest` `:462`）。需要真适配器的五个用例走
`ATREEVIEWER_FULL=1`，跳过时报设备探测给出的原因。像素级的判定属验收门
`tools/visual_acceptance.py:Capture.step_arp_pair` `:8050`：同一个场景、同一个渲
染器拍四帧 -- `reference`（本次会话从没开过开关）、`off`、`on`、`back` -- 比较
PNG 字节，三条关系都要成立：off 就是 reference，on 不是，回落以后又是。中间那条
是断言而不是描述，否则一个开关画了两遍出货帧的构建照样能过。这一遍写进
`out_dir`，不写进 `BASELINE_DIR`，并用 step 12 那对归档指纹自证；`finally` 里把
开关放回原样，因为同一条裁定还禁止持久化 ARP。面板一侧另有一条：ARP 的参数一个都
不落 `QSettings`，由 `tests/test_advrender_panel.py` 的
`test_no_arp_parameter_is_written_to_the_store`（`:1715`）守着。

## 13. 无效的开关必须自证

没生效的开关要说出为什么 -- 第 6 节的错误词汇管的是抛异常的一侧，
`docs/CONTRACT.md` 10.3 把同一条规则推给什么都不画的叠加层，10.101 再把它推到这
条旁路上，并要求分三层交代：管线那一层的每一遍、渲染器那一层的每一帧，最后是可归
因到画面的一层。ARP 三层都接了线，缺任何一层都会留下一个只能靠猜的开关。

槽位级在 `advrender/pipeline.py`。`PASS_SLOTS` `:159` 是 11 个槽位，一个被开关拿
掉的遍根本不进这一帧的 `route` -- 开关是减一遍，不是乘上一个中性值 -- 于是
`arp_stats`（`:823`）的 `passes[slot]` 同时给出 `in_route`、`encoded`、
`contributed`、`skips` 与 `last_reason`（`:255`），后者是一条 ASCII 句子，说明这
一遍为什么没编码，按 `REASON_LIMIT` `:190` 截断，因为它得活着走完一条状态栏。

帧级在同文件的 `frame_defect` `:550` 与 `renderer.py:_arp_frame_verdict`
`:3798`。`CORE_SLOTS` `:185` -- `visibility`、`shading`、`tonemap` -- 是开关拿不
掉的三个槽位，也是这一帧画面的三个写入者；任何一遍这一帧什么都没画，
`frame_defect` 就把答案写成一句话，`_render_arp` 拒绝提交这一帧，而不是把上一帧
留在附件里的 texel 当作新画面呈出去。被扣下那一帧的 stage 报告照样保留
（`:3753-3762`）：`reason` 引用它们，一句没有数字支撑的指控不算交代。

出货开关在 ARP 帧里失效要有一句：`_arp_frame_notes_for` `:3602` 按固定顺序写。真
实的一条是通道选择 -- 用户把通道切到非默认值而这一帧是 ARP 帧，`notes` 里就会出
现一句以
`arp draws the shaded colour, so the channel selection '%s' is not applied` 起头
的话（`:3630-3633`），后半句给的正是原因：读通道的 pass A 在这个分支里根本不跑。
同一张表还负责 debug 叠层、选中描边、compute 体素后端、`voxel_brick` 粒度与背景
开关。

这些句子最终落在应答里：`_arp_note_lane` `:4052` 把列表交给
`stats()["arp"]["notes"]`（`:3946`），`cli/controller.py:_arp_stats_block`
`:5372` 原样转发，应答的 `texts.arp` 车道由
`cli/controller.py:HeadlessController._renderer_notes`（`:4355`）列出。只想知道
为什么没开的调用方走 `HeadlessController.arp_availability` `:2882`：三种不同的空
-- 表不在树里、绑定的渲染器没有 ARP 成员、渲染器接了请求但建不出旁路 -- 各占一条
gap，最后合成一句 `reason`，其中第三种是从渲染器自己的
`stats()["arp"]["reason"]` 读回来的，控制器不另立一套说法。

## 14. 计时有两种口径

`renderer.py` 的模块文档先把出货口径说死：`last_frame_ms` 是
`time.perf_counter()` 夹住编码与 `queue.submit` 的墙钟，读作*应用为产出这一帧忙
了多久*，永远不是一句关于 GPU 的话。ARP 侧的每一个毫秒都是同一种东西：
`arp_stats` 给的是每条遍的 `cpu_ms` 与 `cpu_ms_total`，整块带着
`"timing": "cpu"`（`:862`），`ao.py`、`hiz.py`、`shadow.py`、`post.py`、
`raster.py` 的 `*_ms` 键全是这么量的。`advrender/pipeline.py` 为此专门写了一段：
时间戳查询在这台机器上确实存在，但渲染用的共享默认设备只申请
`device.py:PREFERRED_FEATURES` `:329` 这一条（`("primitive-index",)`），不含
`timestamp-query`，所以这张表里没有任何一条车道装得下设备侧数字 -- 而它连那一样
也只是一厢情愿：`advrender/raster.py:ArpVisibilityStage._wants_primitive_index`
`:658` 读的是 `device.features`，`arp_mesh_indexed.wgsl` 那一支要等这扇软门验过
才走，`tests/test_advrender_device_features.py` 守的就是门本身。

设备侧只有一个数：`gpu_time.py:CompletionSentinel` `:67`。`arm`（`:131`）在编码
器末尾追加一条四字节 copy，`collect`（`:146`）对这条 copy 的目的地做 `map_sync`
-- wgpu-core 只在队列走过那条 copy 之后才让 map 返回，所以映射成功且读回
`SENTINEL_MAGIC`（`:54`）就是这一帧完成的证据，读不回那个魔数就报 `None` 而不是
猜一个。两条分支都装它：`_render_arp` 在 `submit` 前一行（`:3773`），出货
`_render` 也在同一位置（`:4438`），门是 `set_gpu_wait_measurement`（`:4566`），
默认关着，只有本来就要下载这一帧的调用方才打开它 -- CLI 的帧门、验收跑、
`tools/gpu_wait_baseline.py`。

两种口径各自能说什么、不能说什么，代码写得很清楚。`last_gpu_wait_ms` 从 `submit`
之前一刻起算，含 `submit` 调用本身与 CPU 的唤醒，因此它是 GPU 区间的上界而不是那
个区间；`_arp_section` 拿到它时把 `timing` 从 `cpu` 翻成 `cpu+gpu_wait`
（`:3941`）。`_arp_pipeline_stats` 的文档（`:3846-3852`）补了另一半：那一个设备
读数覆盖的是整条提交，不是每条遍，所以 per-pass 那张表读不到它，也绝不能反过来用
帧的等待去解释某一遍的 `cpu_ms`。真正的设备时间戳留在 `gpu_time.timestamp_probe`
`:237` 里量：它自建设备、申请 `timestamp-query`，把同一段 GPU 工作报成 `gpu_ms`
（纯 GPU 区间）与 `wait_ms`（渲染器公布的那个量），于是上界与区间差多少是一条测
出来的句子，而不是一句断言。它只是文档与工具的证人，不进渲染路径。

## 15. ARP 的测试分布

ARP 的测试基本按模块边界一个文件（21 个文件里 10 个贴着模块，另外 11 个管的是跨
边界的事）：

    test_advrender_params.py       参数表本身：50 键、区间、门禁表与表一致
    test_advrender_abi.py          shader 文本、打包字节、可见性 id、loader 拼装
    test_advrender_sources.py      合并绘制集：四块缓冲与渲染器自己的记录
    test_advrender_visibility.py   visibility、ground、shading 三遍的绑定与含义
    test_advrender_shadow.py       阴影图与 Hi-Z 金字塔
    test_advrender_shadowlib.py    两个阴影/Hi-Z 库文件：纪律、签名、CPU 镜像
    test_advrender_ao.py           三个 AO 遍与 post 链
    test_advrender_ao_shading.py   遮蔽项的作用半径：已着色纹素还能被改多少
    test_advrender_post.py         合成与色调映射欠画面什么
    test_advrender_taa_history.py  时域遍到底有没有拿到上一帧
    test_advrender_stages.py       槽位装配：SLOT_MAP 与 pipeline 的顺序一致
    test_advrender_pipeline.py     遍序、开关路由、失败策略、靶的生命周期
    test_advrender_bindcache.py    什么都没改的一帧不必重绑任何东西
    test_advrender_frame_truth.py  一帧必须呈上自己画的图，而不是继承来的那张
    test_advrender_determinism.py  同一套配置的两次渲染是同一张图
    test_advrender_seam.py         renderer.py 自己欠的那两条：路由与自证
    test_advrender_parity.py       ARP-off 的结构性承诺（第 12 节）
    test_advrender_panel.py        面板：控件全部来自表，且没有值落进 QSettings
    test_advrender_cli.py          arp 动词三种形态端到端
    test_advrender_device_features.py 共享设备的 preferred-feature 软门
    test_advrender_acceptance.py   旁路帧要在真资产上证明的东西

档位这条线要说清楚，否则一次绿跑会被读成一次全跑：这些文件不建窗口，
`test_advrender_panel.py` 之外的连 Qt 都不碰；需要真适配器的帧用例一律在 `setUp`
里读 `ATREEVIEWER_FULL=1` 与设备探测
（`tests/test_advrender_acceptance.py:TestArpFrame` `:398`、
`tests/test_advrender_ao.py:AoGpuCase` `:2890`），条件不满足就整块跳过并报出探测
给的原因 -- 门放在 `setUp` 而不是用例体内，是因为体内跳过照样付了那次设备探测。
设备级的最终判定不属任何套件，属两道门：`tools/visual_acceptance.py` 的像素与
arp pair，以及 `tools/gpu_frame_time.py` 的逐单元格 GPU 时间。后者的判读规则由
`tests/test_gpu_frame_time.py` 守着，其中两条与 ARP 直接有关：`arp` 列按编码器标
签定性（第 9 节），而一次 resize 之后 ARP 的 Hi-Z 会在还开着的 `atree-arp-frame`
里面另起一条 `arp-hiz-clear`（`advrender/hiz.py:HizStage.reset` `:785`），所以一
帧等于一条提交在这条管线上并不成立 -- 探针只解析那次提交有权触达的那段槽位
（`tools/gpu_frame_time.py:FrameProbe._resolvable_prefix` `:850`）。
