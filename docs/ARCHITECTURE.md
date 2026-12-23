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
个叶节点携带所在部件完整的四到七级 LOD 层级，两组从不重叠；每个网格表示都属于一
个独立部件，这个部件由许多叶节点共享 -- 资产 A 里，1181 个叶节点槽位共引用 7 个
网格行，另有 1224 个体素行。层化还依赖另外两处读取：`instance_index` 不是节点索
引；头部的 `mesh_bounds_min` / `mesh_bounds_max` 等于根节点的边界，`mesh_sphere`
却不等于根节点的 `lod_sphere`。

解码按表示惰性完成，这正是交互式查看器需要的：选中一个节点的代价只是一个表示，而
不是整个文件。缓存对重复调用返回同一个对象，`render.GeometryCache` 因此能按标识
给 GPU 缓冲区建键。实测：解码 D 的全部 164 个体素表示（124979 个体素）耗时 0.066
s，解码 A 的全部 7 个网格表示（1916371 个三角形）耗时 0.145 s，解码 A 的 1224
个体素表示（1018516 个体素）耗时 0.53 s。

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
