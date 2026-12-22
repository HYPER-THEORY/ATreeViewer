# NAMING.md -- `representation` 术语契约

状态：**已裁定，有约束力。** 第 1 轮提出了本表；用户已就 Q1..Q10 给出裁定，本修
订再把这些裁定逐条写回。负责实现的成员遵循本表；本文的内容还没落到产品代码里，改
名这一步本身要走第 5 节规则 6 的串行流程。

记录状态：本文引用了历轮换名波的排查报告，而这些报告所在的那组文件
（`docs/review/`，加上 `docs/v4_gaplist.md` 与 `docs/order_impact.md`）已于
2026-12-14 退役，要到提交 `c8ed955` 那一版里才读得到。本文还引用了一个已不存在的
测试文件 -- `tests/test_ui_app.py` 于 2026-12-15 退役。这些引用交代的是一条裁定
的出处，不是指向现存文件的指针；有约束力的词表本身、门禁行和 `tools/_rename.py`
都不受这两次退役影响。

范围：彻底退役查看器术语 `part` 与 `cluster`，改用 `representation`，不保留向后
兼容。覆盖的对象包括代码标识符、CLI 命令与参数记号、JSON 键、查看器用来定位这些
字节的盘上数组与记录字段名、窗口布局与验收清单已写进磁盘的键、用户可见文案，还有
`README.md` 与 `docs/` 的措辞。

证据基线：实测跑在 `dev/2` 的 `4d19774` 上，解释器用 `py`。这个提交上的 main 仍
持有改名前的容器、独立判定基准和合成写入器，`docs/FORMAT.md` 也还是移植之前的版
本。第 1 轮的数字取自 `c04c55f`，现已作废；当前数字见第 4 节。这项测量的机器可读
版本就是 `tools/_rename.py`，也就是随本修订加入的试运行扫描器（第 5 节规则 5，门
禁 G4）。

已应用的裁定如下，每条占一行。第 6 节记录每条裁定的措辞与落点。

* Q1 第一个坐标空间是 **`local`**，既不是 `part` 也不是 `representation`；未知的
  空间取值现在直接抛异常，不再往下透传。
* Q2 **盘上名称同样变更**：`ARRAY_NAMES`、dtype 表的键、dtype 字段
  `mesh_cluster_index` 都遵循本表。字节仍按位置定位；`docs/FORMAT.md` 沿用构建方
  的名称，仍是字节含义的权威。
* Q3 采纳完整的归属方列表，并附上实测代价（第 3.3 节）。
* Q4 采纳归属实例的语义变更，并把这项变更记入契约。
* Q5 多键回退读取器直接**删除**，不改名。
* Q6 `pick` 的文法记号不变，只有配套文档随之调整。
* Q7 `describe` 的应答里，寻址行的顶层键是 `representations`。
* Q8 `parts_lost_below` 变为 `rows_lost_below`，清单也不新增版本字段。
* Q9 `voxel_label` / `mesh_label` 逐字节保持不变；两者打印的数字改为 LOD 索引，
  LOD0 最细。
* Q10 大纲视图徽标保留索引本身：`vox 7` 原样不动（不加哈希），因为 `pick` 接受的
  就是一个索引。

--------------------------------------------------------------------------------
## 1. 术语边界

### 1.1 表示是什么

一个**表示**是节点能显示成的一种几何形式。每个表示恰好是文件表示表里的一行，也就
是构建方源码声明为 `PackedRepresentation` 的那一行。表示分两种：

* 一个**网格表示** -- 精确的源表面，`lod_error == 0.0`，内容是三角形，由
  `node.mesh_representation_index` 索引；
* 一个**体素表示** -- 一个 LOD 层级，`lod_error == voxel size`，内容是砖块和体
  素，访问时走节点 `voxel_representation_indices` 里的
  `[voxel_index_offset, voxel_index_offset + voxel_index_count)` 这一段。

如果一句话说的是*文件里构建方的那条打包记录*，而不是一种可显示的形式，就该叫它**
表示行**；如果想强调构建方装配出了这条记录，就该叫**打包行**。`part row` 和
`cluster row` 都绝不使用，也绝不引入第三个新名词。两种说法指的是同一条记录，只是
句子的主语不同，所以一个名称兼指两者；需要回指这条记录时，靠 `docs/FORMAT.md` 第
4 节的标题来定位（W2）。

两个名称不得混同：

* **表示**是那条记录；**表示索引**是这条记录在表里的行号；
* 一个 **`RepresentationId`** 是一次 *pick*：它是二元组 (node, representation)，
  再带上这一对携带的 kind、label 与 LOD 误差。类名本来就是对的，不作变更；改名的
  只有 `cluster` 字段。

`RepresentationId` 仍是唯一一个以 pick 身份跨过层级边界的对象，也仍不可迭代（契
约 10.1），所以 `for part in rep` 照旧抛出 `TypeError` -- 这一行代码里的循环变量
同样要去掉这个已退役的词。

### 1.2 相邻概念与不改动的内容

| 术语 | 是否保留名称 | 原因 |
| --- | --- | --- |
| `node` | 是 | 一个 BVH 节点；拥有 0..1 个网格表示、0..N 个体素表示 |
| `instance` | 是 | 文件仍存储 `PackedInstance`（52 字节：3x4 变换 + max_scale）；每个叶节点都指代其中一个 |
| `brick` | 是 | 一个体素表示*内部*的 4x4x4 体素分组；与打包无关 |
| `material`、`material_range`、`decode_info` | 是 | 各自角色不变；材质范围指某个表示里元素的一段连续游程 |
| `element` | 是 | 表示的绘制单位：网格里是一个三角形，体素里是一块砖 |
| `subtree`、`mip`、`lod_error`、`bounds`、`lod_sphere` | 是 | 都是结构概念，与打包无关 |

只有一条规则的含义原样保留、只改措辞：叶节点的表示在自己的空间里，必须经节点的实
例变换推送过去；内部节点的体素表示是装配空间的代理，必须用恒等变换绘制。

### 1.3 `part` 曾有的含义与各自的替代名称

`part` 原本是构建方给多个实例共用的源网格取的身份名。随包发布的 `PackedInstance`
没有 `part_index`，所以文件根本不再指称任何 part。查看器里剩下的 `part` 用法分
成四种不同的概念，各自使用一个名称，而不是共用一个兼指多物的替代词：

| 旧含义 | 当今示例 | 新名称 |
| --- | --- | --- |
| (P1) 网格表示的源网格身份 | `part_of_mesh_cluster(c)`、`instances["part_index"]`、`node_summary["part"]`、`summary["parts"]`、`HierarchyIndex.mesh_owner_part` | **已删除。** 取而代之的是引用这个表示的节点集合：`representation_nodes(index)` 与 `representation_owner_node(index)`（第 3.3 节） |
| (P2) 表示自身的顶点在哪个坐标空间里 | `SPACE_PART = "part"`、`cluster_space(...) -> "part"`、`pack_draw_params(space="part")` | `SPACE_LOCAL = "local"`（Q1），其余任何取值一律拒绝（下方规则 P2-reject） |
| (P3) fixture 侧把一个网格连同它的体素层级归为一组 | `AtreeBuilder.add_part(mesh, voxels)`、`builder.parts`、`add_instance(part_index, transform)` | **已删除。** 这个分组其实早就存在：`node.mesh_representation_index` 加上节点的体素区间，正是 `add_node` 写进去的内容 |
| (P4) 只是普通英文单词（"the part of the file that ..."、"apart"、"partial"、"partition"、"parts of a split string"） | `status_text.py`、`theme.py`、`dock_manager.py`、`_deps.py`、`protocol.py` 的大部分 | **不变。** 不算命中，绝不机械改名 |

（P2-reject，源自 Q1。）空间字符串是一个封闭集合，恰好只有两个取值；凡是决定或使
用空间的地方，都要拒绝第三个取值。改名与拒绝落在同一个提交里，这正是裁定要求的：

* `atreeviewer/render/geometry.py:91-93` 是那张槽位表 -- `DRAW_SPACE_LOCAL`、
  `DRAW_SPACE_ASSEMBLY`、`DRAW_SPACE_LANES` -- 而 `normalize_draw_space`
  （`:842-858`）碰到集合之外的任何取值就抛出 `GeometryUploadError`，附带的报错文
  字是 "draw space %r is not one of %s, so it has no lane 21 value and no
  transform rule"。原先那个静默默认值
  `view[21] = 1 if str(space) == "assembly" else 0` 已删除；槽位 21 与
  `DRAW_PARAMS_LANES` 都没有移动。
* 原先靠 `getattr(geo, "space", "part")` 猜空间的读取，连同回退值一并删掉了：
  `render/geometry.py:upload`（`:1352`）在构造 `GpuGeometry` 时归一化每个成员，
  `transform_for`（`:1484`）在打包路径上做同样的事。空间缺失或拼错时会抛出异常，
  而不是挑出一个槽位。
* `atreeviewer/core/model.py::HierarchyIndex.space_name`（`:636-658`）照旧拒绝没
  人引用的行，`render/geometry.py::transform_for` 照旧拒绝读不出来的空间。这两处
  的行为正是本裁定要普遍推行的；空间这条路径上没有留下任何 `else` 分支。
* `atreeviewer/cli/_fallback.py:_check_hierarchy` 在 `:1221` 报告这两个记号，所
  以某一行到底属于哪个空间，降级读取器不可能与核心读取器给出不同的答案 -- 这条对
  等规则由 dev6 在 `4625d26` 定下。

每处调用点配一条断言，用的是一行合成数据 -- 它的空间两个取值都不是。断言的是
`pack_draw_params(space="asembly")` 会抛出，而不是断言它返回槽位 21 == 0。

（P4）正是第 5 节禁止盲目执行 `s/part/representation/` 的原因。
`tools/_rename.py` 如今在 `4d19774` 上做分类，而不是猜测：**`part` 串上有 321 个
需处理命中，分布在 41 个文件中（301 个不同行）**；对照之下，**`part` 串上有 92
个 `keep:english` 命中，分布在 45 个文件中**（两个词合计 162 个 `keep:english`
命中，分布在 43 个文件中），`part` 上一共有 292 个保留命中。需处理的部分拆成 66
个标识符、59 个空间取值、25 个符号删除、27 个 JSON 键、14 个 dtype 名、9 条用户
可见消息、4 个归档键、2 个隐藏标识符、1 个兼容读取器、114 处注释/docstring/正文
改写。第 1 轮手工报出的是 401 个 `part` 需处理命中；差别来自重新分类，而非工作量
减少 -- 状态构造器里一个 `parts` 局部变量只是普通英文词，属于 P4 而不是删除项，
扫描器如今会这样说明，而不是猜测。有一类审阅情形值得点名：*测试函数名*里的
`parts` 可能只是普通英文 -- `test_ui_app.py:1611` 的
`test_shutdown_is_idempotent_and_tolerates_missing_parts` 讲的是 Qt 对象，不是表
示。所以这类命中要报告出来，而不是自动丢弃，交给人逐个名字判定。这就是这个扫描器
与 sed 之间的全部差别。

### 1.4 两种语域，防止长词腐蚀代码

`representation` 很长。只要定义文件以外的读者能看见一个名称，这个名称就必须用规
范语域；简短语域只能出现在函数体内部。

* **规范语域（强制）** -- 公开方法名与参数、dataclass 与 numpy dtype 里的字段
  名、JSON 键、CLI 记号、模块级常量、WGSL 结构体字段、错误与状态字符串里出现的名
  称，一律写作 `representation`、`representations`、`representation_index`、
  `representation_count`。
* **简短语域（仅限函数局部绑定和既有的 `rep_*` 键族）** -- `rep` 指一个
  `RepresentationId`（这已是本仓库的风格），`rep_index` 指一个整数行号。
* `reps` 绝不充当公开名称，`rid` 和 `geom` 绝不用，也绝不用其他拼写 -- 那些拼写
  看不出这个值是两者中的哪一个。

具体来说：`HierarchyProjection.rep_cluster` 改为 `rep_index`（这个名称本就在
`rep_` 族里，与 `rep_kind` 并列），`AtreeResource.cluster(index)` 改为
`representation(index)`，而不是 `rep(index)`。

### 1.5 构建方原生名称：FORMAT.md 的措辞约定

`docs/FORMAT.md` 描述的是构建方产出的文件。构建方的 C++ 源码把记录叫作
`PackedRepresentation`、`PackedInstance`、`PackedNode`，把字段叫作
`meshRepresentationIndex`、`voxelIndexCount`。查看器不能再有第二套词汇，所以构建
方的这些名称一律隔离开来。

* **W1 -- 查看器词汇作主语。** 句子谈查看器存储了什么、返回了什么、绘制了什么、
  拒绝了什么时，主语一律用 `representation`。关于查看器行为的断言，主语绝不能是
  构建方的原生名称。
* **W2 -- 每个结构一处括注。** FORMAT.md 第 4 节里每个讲结构的小节，都先写查看器
  名，再引出它对应的源符号，形式严格如下：

  `### Representation record (56 bytes; builder source name: `
  PackedRepresentation`)`

  标题之后，这个小节里就只用 `representation`。
* **W3 -- 构建方正文需要标记。** 只要句子转述的是构建方自己的说法，或它自己文件
  里的内容，就必须以 `as the builder names it,` 开头，外来标识符加上反引号。例
  如：`as the builder names it, `voxelIndexCount
  ` is ordered "fine to coarse: LOD0 is the finest" (AssemblyTreeResources.h).`
* **W4 -- camelCase 意味着“不是我们的 API”。** 约定如此：加了反引号的 camelCase
  标识符都是构建方的源符号，查看器的符号一律用 snake_case。两套名称在外观上完全
  分开，读者就不会把 `PackedInstance` 误认成 python 名称。
* **W5 -- 退役的空间词只出现一次，空间本身叫 `local`。** `docs/FORMAT.md` 第 6
  节在 `1d55246` 上已题为 "Spaces: what a representation lives in"，这个标题保留
  下来，比第 1 轮的提案更好，因为它陈述的是问题本身，不是一个名称。对构建方还缺
  的这一处交代，留作一句带标记的话：
  `as the builder names it, the first space is "part space"`。查看器树里这个短语
  不再有第二处。这次改名之后，供查看器使用的取值也没有一个拼作 `part`（Q1：取值
  是 `local`）。
* **W6 -- `docs/CONTRACT.md` 与 `docs/ARCHITECTURE.md` 是查看器文档。** 这两份文
  档拿不到 W2/W3 的许可：通篇用 `representation`，提到构建方时只能给出指向
  FORMAT.md 的指针。
* **W7 -- 本表是唯一同时列出两种拼写的地方。** 成员不得在自己的文档里另加第二个
  术语表，`NAMING.md` 也不得复制进 FORMAT.md。
* **W8 -- 改名的盘上名称仍按位置定位（Q2）。** `ARRAY_NAMES` 和 dtype 表的键，还
  有 `container.py`、`_fallback.py`、`synth_atree.py` 里的记录字段名，都是查看器
  给一段字节范围取的名字。字节从不移动，也没有哪个读取器会按打印出来的名称去找某
  一节。构建方 `kArrayNames` 的顺序含义仍以 `docs/FORMAT.md` 第 3 节为权威。本契
  约改动的名称只要也出现在那里，FORMAT.md 就同时写上这两个名字：构建方的名字作定
  义，查看器的名字作别名。正因如此，元素尺寸断言
  （`ARRAY_ELEMENT_SIZES[4] == REPRESENTATION_DTYPE.itemsize == 56`）核对的是构
  建方的宽度，不是凭记忆的宽度。

--------------------------------------------------------------------------------
## 2. 映射表

行数：190 个条目（A：127，B：34，C：9，D：20），数的是 `4d19774` 的那张表，也就
是 Q1..Q10 流程加入 A91b 与 C06b 之后的状态。"old -> new"；DELETE 表示这个名称消
失，同一张表里没有替代。
### 2.A 标识符（类型、函数、方法、字段、变量、常量）

core/container.py（这个文件归 dev3；之所以列在这里，是因为这些名称是共享的，也因
为 Q2 已裁定：盘上名称要随它们一起变更）：

| id | 旧 | 新 |
| --- | --- | --- |
| A01 | `ARRAY_NAMES[4] == "clusters"` | `"representations"`（Q2，已不再是提案） |
| A02 | `ARRAY_NAMES[3] == "voxel_cluster_indices"` | `"voxel_representation_indices"`（Q2） |
| A03 | `CLUSTER_DTYPE` | `REPRESENTATION_DTYPE` |
| A04 | `CLUSTER_FLAG_VOXEL` | **没有常量替代它**：representation 行带的是一个 `type` 字段，而不是标志位掩码；`REPRESENTATION_TYPE_MESH` 取 0，`REPRESENTATION_TYPE_VOXEL` 取 1（`container.py:1167-1168`） |
| A05 | A03/A04 在 `__all__` 中的条目 | `REPRESENTATION_DTYPE`，再加上 替代这个标志常量的 `REPRESENTATION_ARRAY` 与两个 `REPRESENTATION_TYPE_*` 条目，排序保持不变（位于 `container.py:1213-1217`） |
| A06 | `NODE_DTYPE` 字段 `mesh_cluster_index` | `mesh_representation_index`（Q2）。在 76 字节的节点记录里，字节偏移 60 不变，`ARRAY_ELEMENT_SIZES[2] == NODE_DTYPE.itemsize == 76` 也不变 |
| A07 | `array_dtypes()` 字典的键，以及读取这些键用的 `views["clusters"]` / `views["voxel_cluster_indices"]` 下标 | 跟随 A01/A02 -- 耦合点正在这里：任何一边单独改动都会破坏 oracle（第 4 节耦合报告） |
| A08 | 注释与 docstring："per cluster strides keep working"、"one cluster"，以及 `attribute_dtype` 的 docstring | 改用 representation 措辞。`HEADER_DTYPE` 的字段名（`counts`、`mesh_sphere`、...）和 `ARRAY_ELEMENT_SIZES` 的取值都不含退役词，不在改名之列；`builder_version`、`max_cluster_bricks` 与尾部填充已在 `9a0f03b` 移除，本契约不涉及它们 |

core/model.py：

| id | 旧 | 新 |
| --- | --- | --- |
| A09 | `SPACE_PART = "part"` | `SPACE_LOCAL = "local"`（Q1）。这里改的是取值，不是同义词：第 1 轮提案过 `"representation"`，当时就否决了 |
| A10 | `SPACE_ASSEMBLY = "assembly"` | 不变 |
| A11 | `RepresentationId.cluster`（字段） | `RepresentationId.representation_index` |
| A12 | `Geometry.cluster`（字段） | `Geometry.representation_index` |
| A13 | `Geometry.space` 的取值 | 跟随 A09；字段名不变 |
| A14 | `HierarchyIndex.clusters` | 定名为 `HierarchyIndex.representation_rows`，而不是 `.representations` -- 那个名称是按节点返回的 id 列表（`A26`），也是负载本身给槽位 4 定的数组标签，所以行表需要一个自己的名字。见第 9.3 节 |
| A15 | `HierarchyIndex.cluster_count` | `HierarchyIndex.representation_count` |
| A16 | `HierarchyIndex.voxel_cluster_indices` | `voxel_representation_indices` |
| A17 | `HierarchyIndex.cluster_is_voxel` | `representation_is_voxel` |
| A18 | `HierarchyIndex.cluster_space` | `representation_space` |
| A19 | `HierarchyIndex.cluster_owner_nodes` | `representation_owner_node`（标量 int64，无引用时为 -1；Q3） |
| A20 | `HierarchyIndex.mesh_owner_instance` | `representation_owner_instance`（Q4） |
| A21 | `HierarchyIndex.mesh_owner_part` | DELETE（已发布的模型里没有这个访问器） |
| A22 | `__init__` 中的局部变量 `owner_part`、`part` | DELETE |
| A23 | `HierarchyIndex.__init__(nodes, clusters, instances, voxel_cluster_indices)` | `(nodes, representations, instances, voxel_representation_indices)` |
| A24 | `HierarchyIndex.space_name(cluster)` | `space_name(representation_index)` |
| A25 | `HierarchyIndex.node_voxel_clusters(node)` | `node_voxel_representations(node)` |
| A26 | `HierarchyIndex.representations(node)` | 不变（本已正确） |
| A27 | `HierarchyIndex._fill_voxel_space` | 名称不变；两条错误字符串要改（D08） |
| A28 | `HierarchyProjection.rep_cluster` | `rep_index` |
| A29 | `HierarchyProjection.rep_kind`、`REP_*`、`REP_KIND_NAMES` | 不变 |
| A30 | `HierarchyProjection.clusters_own` | `reps_own` |
| A31 | `HierarchyProjection.clusters_subtree` | `reps_subtree` |
| A32 | `HierarchyProjection.cluster_triangles` | `representation_triangles` |
| A33 | `HierarchyProjection.cluster_voxels` | `representation_voxels` |
| A34 | `HierarchyProjection.cluster_bricks` | `representation_bricks` |
| A35 | `HierarchyProjection.cluster_elements` | `representation_elements` |
| A36 | `HierarchyProjection.cluster_is_voxel` | `representation_is_voxel` |
| A37 | `HierarchyProjection.__init__(nodes, clusters, voxel_cluster_indices=None)` | `(nodes, representations, voxel_representation_indices=None)` |
| A38 | `HierarchyProjection._build_cluster_arrays` | `_build_representation_arrays` |
| A39 | `HierarchyProjection._build_representatives(..., clusters, ...)` | `(..., representations, ...)` |
| A40 | `HierarchyProjection._voxel_flat(voxel_cluster_indices, ...)` | `(voxel_representation_indices, ...)` |
| A41 | 模块 docstring："what clusters a node owns, what space a cluster lives in"、"a part's mesh clusters" | 改用 representation 措辞（D01） |
| A42 | `voxel_label` / `mesh_label` | 名称不变；`voxel_label` 的 `rank` 参数改为 `lod_index`（Q9）-- **已落定**：`model.py:voxel_label`（`:1318`），内容是 `def voxel_label(node, lod_index, lod_error)`；还有六个局部变量仍写作 `rank`，分别在 dev3 的 `facade.py` 和 dev5 的 `test_core_format.py` 里，按 W-POLICY-A42 暂缓；格式见 D02/D03 |

core/resource.py：

| id | 旧 | 新 |
| --- | --- | --- |
| A43 | `AtreeResource.clusters` | `.representation_rows` -- 定下这个名字，而不是 `.representations`：`representations(node)` 是按节点返回的 id 列表（A26），`representations` 又是槽位 4 对外发布的数组标签，所以这张表要有自己的名字（见 9.3） |
| A44 | `AtreeResource.voxel_cluster_indices` | `.voxel_representation_indices` |
| A45 | `cluster_count()` | `representation_count()` |
| A46 | `node_mesh_cluster(node)` | `node_mesh_representation(node)` |
| A47 | `node_voxel_clusters(node)` | `node_voxel_representations(node)` |
| A48 | `cluster(index)` | `representation(index)` |
| A49 | `_check_cluster(cluster)` | `_check_representation(index)` |
| A50 | `cluster_space(cluster)` | `representation_space(index)` |
| A51 | `is_voxel_cluster(cluster)` | `is_voxel_representation(index)` |
| A52 | `instance_of_cluster(cluster)` | `representation_owner_instance(index)`（Q4） |
| A53 | `part_of_mesh_cluster(cluster)` | DELETE；见 A54/A55 |
| A54 | （新增） | `representation_owner_node(index)` -- 第 3.3 节 |
| A55 | （新增） | `representation_nodes(index)` -- 第 3.3 节 |
| A56 | `decode_info(cluster)` | `decode_info(representation_index)`（仅参数） |
| A57 | `material_ids_of_cluster(cluster)` | `material_ids_of_representation(index)` |
| A58 | `_material_ranges_of(cluster)` | `_material_ranges_of(index)` |
| A59 | `geometry(cluster)` | `geometry(index)` |
| A60 | `_cluster_attribute_dtype` | `_representation_attribute_dtype` |
| A61 | `_decode_mesh_cluster` | `_decode_mesh_representation` |
| A62 | `_decode_voxel_cluster` | `_decode_voxel_representation` |
| A63 | `_geometry_cache`（以 cluster id 为键） | 注释里的键名 -> `representation_index`；字典名不变 |
| A64 | `transformed_positions(node, cluster)` | `(node, representation_index)` |
| A65 | `assembly_bounds(node, cluster)` | `(node, representation_index)` |
| A66 | `cluster_summary(rep)` | `representation_summary(rep)` |
| A67 | `_part_ids()` | DELETE |
| A68 | `representation_dict(rep)` | 名称不变；键见 B06 |
| A69 | `_check_decode_infos(clusters, decode_infos)` | `(representations, decode_infos)` |
| A70 | `from .model import SPACE_PART` | `SPACE_LOCAL` |
| A71 | `AtreeResource.builder_version` 属性，以及 `summary()["builder_version"]` | DELETE。在 `4d19774` 上确认已死，不是假设：已发布的头部没有这个字段，所以属性第一次调用就抛 `AttributeError`（当时位于 resource.py:175-177 和 :760，两处都已从合并后的代码库里消失）。它和 A21/A67 一起构成加载路径上的断裂，见第 4 节 |
| A72 | 模块 docstring "one Geometry per cluster; clusters are shared between sibling nodes of the same part" | "one Geometry per representation; a representation is shared between the sibling leaves that reference it" |

core/decode.py：要改的只有 docstring 正文里的几个词（`cluster decode info`、
`cluster's first triangle or brick`、`cluster_summary`），不涉及标识符。

cli/controller.py：

| id | 旧 | 新 |
| --- | --- | --- |
| A73 | `cluster_summary(cluster)` | `representation_summary(index)` |
| A74 | `_cluster_summary(cluster)` | `_representation_summary(index)` |
| A75 | `_cluster_lod_error(cluster)` | `_representation_lod_error(index)` |
| A76 | `_cluster_space(cluster)` | `_representation_space(index)` |
| A77 | `_picked_cluster(node)` | `_picked_representation(node)` |
| A78 | `chosen_cluster(node)` | `chosen_representation(node)` |
| A79 | `available_channels(cluster=None)` | `available_channels(representation_index=None)` |
| A80 | `default_cluster`（局部变量） | `default_rep_index` |
| A81 | `node_row` 处的 `part` 局部变量，以及 `resource.part_of_mesh_cluster` 调用 | DELETE（P1） |
| A82 | `published_cluster`（局部变量与应答键） | `published_representation` |
| A83 | `describe` 的键 `cluster` / `cluster_summary` | B13/B14 |

cli/protocol.py：`COMMANDS` 的描述字符串与 `DEBUG_LAYERS` 由 B/D 条目负责；命令
切分器里的局部变量 `parts`/`part` 是 P4，保持不变。

cli/_fallback.py（这个文件归 dev6；名称必须与核心一致）：

| id | 旧 | 新 |
| --- | --- | --- |
| A84 | `FallbackResource.clusters` | `.representations` |
| A85 | `voxel_cluster_indices` | `voxel_representation_indices` |
| A86 | `cluster_count` | `representation_count` |
| A87 | `node_voxel_clusters` | `node_voxel_representations` |
| A88 | `part_of_mesh_cluster` | DELETE，同时新增 `representation_owner_node`（Q3） |
| A89 | `instance_of_cluster` | `representation_owner_instance` |
| A90 | `_cluster_owner` / `_cluster_owner_cache` | `_representation_owner` / `_representation_owner_cache` |
| A91 | `cluster_space` / `is_voxel_cluster` / `material_ids_of_cluster` / `geometry` / `_decode_mesh` / `_decode_voxels` | 采用 A50/A51/A57/A59 的形式 |
| A91b | 它**自己**的字节表：`NODE_DTYPE` 字段 `"mesh_cluster_index"`（：212）、`CLUSTER_DTYPE`（：252 的 `array_dtypes()` 条目，：811 的 `_array("clusters", ...)`）、`ARRAY_NAMES` 槽位 3/4，以及正文里 `part_index` / `max_cluster_bricks` 的提法 | 新拼写与 A01..A06 完全相同，且与 `container.py` 在*同一个提交*内落地。两个读取器若给同一记录字段起了不同的名字，就没法交叉校验：对等测试比较的是各自从两张偏移表推导出的值，只改一侧时比较照样通过，oracle 读的却是错的字节。`tools/_rename.py` 把这种耦合打印为 `coupling [reader-oracle]` |

render 层：

| id | 旧 | 新 |
| --- | --- | --- |
| A92 | `RenderItem.cluster` | `RenderItem.representation_index` |
| A93 | `_Draw.cluster`（renderer） | `_Draw.representation_index` |
| A94 | `FakeGeometry.cluster` | `FakeGeometry.representation_index` |
| A95 | `pack_draw_params(..., cluster=-1)` | `(..., representation_index=-1)`；仍是 lane 29（第 4 节 WGSL 注）。已发布的是规范形式，不是这一行原计划的简短形式 -- 9.4 |
| A96 | `render/_fake.py` 中的 `cube_geometry(cluster=...)`、`brick_voxel_geometry(cluster=...)`、`mesh_geometry(cluster=...)` | `representation_index=` 关键字；`DEFAULT_*` 表的 `"cluster"` 列名 -> `"representation_index"` |
| A97 | `channels.cluster_is_voxel(resource, cluster)` | `representation_is_voxel(resource, index)` |
| A98 | `channels.map_presence(resource, cluster=None)`、`describe_channels`、`_vertex_capability_reason`、`available_channels`、`_used_materials` | `representation_index` 参数 |
| A99 | `geometry.transform_for(resource, node, cluster)` | `(resource, node, representation_index)` |
| A100 | `geometry.GpuGeometry.cluster` | `.representation_index` |
| A101 | 用 `getattr(geo, "cluster", -1)` 拼出的错误字符串 | `getattr(geo, "representation_index", -1)`（D12） |
| A102 | `debug_overlay` 调色板键与图层 id `"cluster_bounds"` | `"representation_bounds"`（B03） |
| A103 | `voxel.py` / `voxel_compute.py` 的 `cluster` 局部变量，以及 docstring 里的词 "one voxel cluster" | `rep_index` / "one voxel representation" |
| A104 | `ui/facade.py::_cluster_kind(row, cluster)` | `_representation_kind(row, rep_index)` |
| A105 | `ui/facade.py::HIERARCHY_BUNDLE_KEYS` 中的成员 `rep_cluster`、`clusters_own` | `rep_index`、`reps_own`（B09/B10） |
| A106 | `ui/facade.py::_bundle_materials(..., cluster_total)` | `(..., representation_total)` |
| A107 | `ui/facade.py` 的回退键元组 `("space", "cluster_space")`、`("mesh_cluster", "part")` | DELETE 掉回退拼写，只读那一个键（见 2.C 规则 C-note 与 Q5） |
| A108 | `ui/facade.py::FallbackController._new_cluster(kind)` | `_new_representation(kind)` |
| A109 | `ui/facade.py` 局部变量 `clusters`、`rep_cluster`、`cluster` | 禁止使用 `reps_or_indices`；改用 `rep_indices` |
| A110 | `ui/hierarchy_outline.py::set_row_representation(row, kind, cluster)` | `(row, kind, rep_index)` |
| A111 | `ui/hierarchy_outline.py` 局部变量 `row_cluster`、`clusters`（束列表） | `row_rep_index`、`rep_indices` |
| A112 | `ui/hierarchy_outline.py::representation_ref(row)` | 不变（本已正确） |
| A113 | `common.wgsl` 中的 WGSL `struct DrawParams { cluster: i32 }` | `rep_index: i32` -- lane 29 不变 |
| A114 | `tests/fixtures/synth_atree.py::AtreeBuilder.add_mesh_cluster(spec, space="part")` | `add_mesh_representation(spec, space="local")`（Q1 同样改动默认值） |
| A115 | `add_voxel_cluster(spec, space="part")` | `add_voxel_representation(spec, space="local")` |
| A116 | `add_part(mesh_cluster, voxel_clusters)` | `add_group(mesh_representation, voxel_representations)`。第 1 轮要求 DELETE；但在 `4d19774` 上，dev4 把这个调用保留成了*受校验的*fixture 分组（`self.groups`，在 `add_node` 中与节点表核对），所以只去掉名称、留下函数。去掉它的 docstring 与三条 `ValueError` 文本里的 `part` 一词 |
| A117 | `self.groups` 条目 `{"mesh_cluster", "voxel_clusters"}` | `{"mesh_representation", "voxel_representations"}`（fixture 清单里的 B08/B09 键对） |
| A118 | `add_instance(part_index, transform)` | **已在 `f7681cb` 完成**：`add_instance(transform)`。这一行留着备查，免得下一轮把同一处"修"两次 |
| A119 | `world_positions(cluster)` | `world_positions(rep_index)` |
| A120 | `synth_atree.CLUSTER_DTYPE`、`CLUSTER_FLAG_VOXEL`、`cluster_space` 列表 | 采用 A03/A04 的形式；这些名字承载的空间*取值*目前是 `"part"`，要改成 `"local"`（Q1） |
| A121 | `synth_atree.INSTANCE_DTYPE` 字段 `part_index` | **已在 `f7681cb` 删除**（52 字节实例，文件在 :161 处就是这么写的）。无需这个名字 |
| A122 | `synth_atree.NODE_DTYPE` 字段 `mesh_cluster_index` | `mesh_representation_index`（Q2），和 A06 落在同一个提交内，让 `write()`/`read_back`/`verify_written` 与读取器保持一致 |
| A123 | `synth_atree.ARRAY_NAMES`、`ELEMENT_SIZES` | 跟随 A01/A02；`ELEMENT_SIZES` 是十一项的元组 `(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)`，必须和 `container.ARRAY_ELEMENT_SIZES` 相等 |
| A124 | `synth_atree.read_back`/`verify_written` 的数组键 | 跟随 A01/A02。`:669`、`:698`、`:945`、`:1138` 这几处的字符串按名字读取 dtype 字段 -- AST 流程看不见这几处，扫描器里列为 `rename-dtype-name` |
| A125 | `synth_assets.py` 局部变量 `part_branch`、`part_leaf`、`branch_levels`、`cube_mesh` | `source_branch`、`source_leaf`，其余不变（P3 fixture 名） |
| A126 | 测试辅助 `cluster_has_brick`、`cluster_at`、`projection_cluster_table`、`EMPTY_BUILDER_CLUSTERS`、`REAL_VOXEL_CLUSTER` | `representation_has_brick`、`representation_at`、`projection_representation_table`、`EMPTY_BUILDER_REPRESENTATIONS`、`REAL_VOXEL_REPRESENTATION` |

### 2.B 对外契约：CLI 记号与 JSON 键

| id | 接口面 | 旧 | 新 |
| --- | --- | --- | --- |
| B01 | CLI 命令名 | 没有任何命令以退役术语命名（`describe`、`nodes`、`node`、`representations`、`pick`、`select`、`channel`、`debug`、...） | **不变** -- 见下方注 |
| B02 | `pick` 的裸数字参数 | 文档中写作 "a cluster id" | 文档中写作 representation index；文法记号保持 `<index-or-label>`，解析顺序的说法只挪进正文（Q6 接受：文法不变，因为 `test_static_rules.py` 会让这个记号与 README 互为镜像） |
| B03 | `debug <layer>` 记号 | `cluster_bounds` | `representation_bounds` |
| B04 | `voxel_granularity` 记号 | `voxel`、`voxel_brick` | 不变 |
| B05 | `info` 应答，`counts`/`arrays` 键 | `clusters`、`voxel_cluster_indices` | `representations`、`voxel_representation_indices`。Q2 已把第 1 轮的这个问题定案：这些键由 `ARRAY_NAMES` 生成，所以 JSON 跟随 A01/A02，不存在"盘上名称保留构建方拼写"这种例外。构建方的数组顺序仍以 `docs/FORMAT.md` 第 3 节为准（W8） |
| B06 | `representations[]` 行、`describe` 的嵌套行、`pick` 应答、通知负载 | `cluster` | `representation_index` |
| B07 | `node_summary` 键 | `part` | DELETE |
| B08 | `node_summary` 键 | `mesh_cluster` | `mesh_representation` |
| B09 | `node_summary` 键 | `voxel_clusters` | `voxel_representations` |
| B10 | `node_summary` 键 | `voxel_levels` | 不变（体素表示的计数；本就不含退役词） |
| B11 | `node_summary` 键 | `representations`、`representation_labels`、`default_representation` | 不变 |
| B12 | `node_summary` 键 | `space` | 不变；随 A09，取值集合变成 `local` / `assembly`，其它取值一律拒绝（P2-reject） |
| B13 | `summary()` 键 | `clusters`、`voxel_clusters`、`mesh_clusters` | `representations`、`voxel_representations`、`mesh_representations` |
| B14 | `summary()` 键 | `parts` | DELETE |
| B15 | `summary()` 键 | `builder_version` | DELETE（正式版头部里没有这个字段） |
| B16 | `describe` 应答键 | `cluster`、`cluster_summary`、`published_cluster` | **`representations`**（Q7 裁定，不是第 1 轮提案的 `representation`）、`representation_summary`、`published_representation`。这条记录这样解读：`representations` 是 `describe` 应答的*顶层*键（`controller.py:3854`），取值仍是单个整数，正如旁边的 `node` 也仍是整数；`representations[]` 内部、`pick` 与各摘要里的每行键仍是 `representation_index`（B06），`node_summary.representations` 仍是那个列表键（B11）。若这条裁定的本意是指摘要字典，要改的就只有这一行和 README 样例 -- 说一声，这个流程改一行就行 |
| B17 | `representation_summary()` 键 | `cluster`、`owner_node`、`owner_instance`、`space`、`kind`、`label`、`elements`、`bricks`、`voxels`、`material_runs`、... | `representation_index`，`owner_node` / `owner_instance` 按 Q3/Q4，`space` 的取值按 A09，其余不变。第 1 轮在这里写的是 `representation`；如今这一项跟 B06 保持一致，因为复数形式 `representations` 留给 B16 |
| B18 | `Geometry.to_info()` 键 | `cluster`、`space`、`elements`、`bricks` | `representation_index`、`space`（`local`/`assembly`），其余不变 |
| B19 | `channel` 目录条目键 | `voxel_cluster` | `voxel_representation` |
| B20 | `nodes` 应答项键 | `part`、`mesh_cluster`、`voxel_clusters`、`chosen` | DELETE `part`；`mesh_representation`、`voxel_representations`、`chosen` 不变 |
| B21 | `pick`/`choose` 通知负载 | `{"node", "cluster", "kind"}` | `{"node", "representation_index", "kind"}` |
| B22 | `stats` 应答 | 所有 `cluster*` 计数器 | `representation*` |
| B23 | 引用键名的错误文本 | `"no cluster %d in this asset (%d clusters)"` | `"no representation %d in this asset (%d representations)"` |
| B24 | `COMMANDS` 中的 `describe` 用法字符串 | "asset detail, node summary and cluster summary" | "asset detail, node summary and representation summary" |
| B25 | `voxel_backend` 用法字符串 | "how voxel clusters are drawn" | "how voxel representations are drawn" |
| B26 | `FACADE_METHODS` | `load, node_ids, node_info, representations, bounds, materials, ...` | 不变 -- 无退役词 |
| B27 | 门面 `REPRESENTATION_KEYS`（10.1 的边界冻结） | `("node","cluster","kind","label","lod_error","is_voxel","space")` | `("node","representation_index","kind","label","lod_error","is_voxel","space")` |
| B28 | 门面 `HIERARCHY_BUNDLE_KEYS` | `rep_cluster`、`clusters_own` | `rep_index`、`reps_own` |
| B29 | 层级束键 `material`、`rep_kind`、`mip`、`subtree_size` | 不变 |
| B30 | `describe_channels` 目录行键 | `voxel_cluster`（B19）、`available`、`reason`、`code`、`group`、`label`、`name` | 仅 B19 改变 |
| B31 | `load`/`wait` 应答计数器 | `nodes`、`clusters` | `nodes`、`representations` |
| B32 | `render` 应答计数器 | 凡出现 `clusters` 之处 | `representations` |
| B33 | CLI `help` 输出 | 从 `COMMANDS` 派生，所以 B24/B25 一改，这里就跟着修正 | 机制不变 |
| B34 | 材质预设文件键 | `atreeviewer_material_preset`、`model`、`params`、`maps` | 不变 -- 无退役术语 |

关于 B01 的注：没有哪个 CLI 命令叫 `cluster` 或 `part`，所以没有动词要改名。
`pick` 本来用的就是 `representation`，`representations <node>` 也已正确。因此退
役这些术语在文法上改动代价为零 -- 把 `representation` 定为唯一用词，主要论据正在
于此。

### 2.C 持久化

实测结果：**只有一份持久化文档带着退役词**，而且它是开发工件，不是用户数据 --
`tools/visual_acceptance.py` 的 `visual_acceptance.json` 清单（C06）。窗口归档、
材质预设和像素基线都不带退役词。所以退役不需要迁移：要改的就是那一处，外加那份可
重新生成的报告内部的一处键改名。

Q2 挪动了本节的边界，所以值得说清哪些东西并*未*移动：数组名不落盘。`ARRAY_NAMES`
字符串只出现在 `info` JSON 里，任何落盘内容里都没有；`.atree` 的字节位置由
`counts[12]` 里的计数定出，所以把 `clusters` 改名成 `representations` 不改变产品
读回的任何文件。扫描器的 `rename-dtype-name` 分桶（105 个命中）正是这一类；在这
里根本不存在迁移，读者却容易误找一个。

| id | 工件 | 审计结果 | 处置 |
| --- | --- | --- | --- |
| C01 | `dock/state`（QSettings） | 不透明的 `saveState()` 数据块；序列化进去的是 objectName，而每个 objectName 都是 `tab_<id>`、`hierarchyOutline`、`viewportHost`、`materialProps*`、`mainStatus`、... -- 没有一个带 `cluster` 或 P1 意义上的 `part` | 无迁移；*就本次变更而言*不提升 `LAYOUT_VERSION` |
| C02 | `dock/layout_mode` | `tabs`、`split_h`、`split_v`、`grid` | 不变 |
| C03 | `dock/order`、`dock/visible` | `hierarchy`、`viewport`、`material` | 不变 |
| C04 | `dock/version` | `LAYOUT_VERSION = 5` | 不因改名而变。若 dev1..dev8 改变了归档几何的含义，是否提升版本号是独立于命名的另一个决定 |
| C05 | 材质预设文件（`PRESET_FORMAT_KEY`、`PRESET_FORMAT_VERSION = 2`） | 无退役键 | 不变 |
| C06 | `visual_acceptance.json` 清单 | 按合并后的现状，`tools/visual_acceptance.py:step_representation`（`:4530`）每行写入 `"representation_index"`（`:4595`）、`"chosen_representation"`（`:4771`）、`"rep_count"`（`:4593`，不变）和 `[representation_index, kind]` 配对的说明（`:4570`），`_outline_row_proof` 里还会写入 `"rows_lost_below"` | **全部落定**，含 Q8：`parts_lost_below` 改为 `rows_lost_below` -- 这里的 `parts` 就是截断掉的大纲行（P4 借了一个领域化的名字），这是裁定，不是沿袭下来的拼写。没有任何东西会读旧键；清单由 `py tools/visual_acceptance.py` 重新生成 |
| C06b | 清单版本字段 | **不新增**（Q8）。清单从来没有版本键；这次变更后也没有归档副本需要存活，所以提升 schema 只会凭空造出一个兼容性问题。日后 leader 若真想要一个，那是另一条裁定，字段名叫 `manifest_version`，不属于命名事项 |
| C07 | `tools/pixel_baseline/*.png`、`tests/cache/debug_font_atlas.png` | 文件名不含退役词 | 不变 |
| C08 | 选中的表示、选择集、绘制集 | 只驻留内存（`Selection`、`_chosen`），从不归档 | 不变 |

规则 C-note（Q5 接受：**删除，不要改名**）。读取器若还接受第二种拼写，就成了兼容
垫片；"不保留向后兼容"的裁定延伸到名称，所以这些元组只保留单一的新键，而不是装下
两种新拼写。实测下来这个集合很小，在此完整列出 -- 扫描器在 2 行上找到 3 个命中，
整个代码库却有 47 行 `first_of`/`facade_value`（facade 24 行、`viewport_tab.py`
20 行、`main_window.py` 3 行，其中两行是定义本身），所以要改的只有这 2 行：

* 落定于 `atreeviewer/ui/facade.py:representation_space`（定义在 `:1079`，元组在
  `:1089`）：元组只剩 `("space",)`。退役的*取值*只报告、不转换
  （`facade.py:RETIRED_ROW_VALUES` `:696-698`），所以遇到 `part` 行时回答 `""`，
  并附一条提示。
* 旧的 `facade.py:2949` 行（较早的提交）对应 `node_info` `:3433`，形状保留：
  `_positive(first_of(row, ("mesh_representation",), None))` 用的是新键（B08）。
  合成的 `part` 键已经没了（B07），这个拼写如今只留在 `:678` 与 `:681` 的拒绝表
  里。

它不在范围内，`("node", "id")`、`("leaf", "is_leaf")`、`("name", "material")`、
`("debug_layers_offered", "debug_layers")` 也不在，理由相同：都不指称任何退役
词。容忍降级的第三方控制器是健壮性问题，本契约不作决定；本契约禁止的只是容忍*旧
的拼写*。留下 `("representation", "cluster")` 这样的元组，恰恰是这项决定禁止的双
拼写失败 -- Q5 的全部要义就在这里。

### 2.D 用户可见文案与文档措辞

| id | 位置 | 旧 | 新 |
| --- | --- | --- | --- |
| D01 | `core/model.py` 模块 docstring | "what clusters a node owns, what space a cluster lives in"；"a part's mesh clusters and a leaf node's voxel levels are in part space" | "what representations a node owns, what space a representation lives in"；"a leaf's mesh representation and its voxel levels are in representation space" |
| D02 | `voxel_label` 格式 | `"node %d voxel LOD %d (%.4f)"` | **逐字节不变**（Q9）。变的是第二个数字的含义和来历：`model.py:voxel_label`（`:1304-1312`）格式化的是存储的 LOD 索引，A42 已发布的那一半随之落定（`:1304`、`:1312` 处的 `lod_index`）；调用点 `model.py:721` 按存储顺序遍历，不做排序；docstring 也从 "Coarse to fine rank and the voxel size" 换成 "The node's LOD index and the voxel size"，LOD 0 最细（`:1306`、`:1308-1309`）。这次反转以 dev7 的 `db03bd9` 为准；本契约只禁止改写打印出的字符串 |
| D03 | `mesh_label` 格式 | `"node %d mesh (%d tris)"` | 不变（Q9 涵盖两个辅助函数）。`tris` 保留，因为它数的是三角形，不指称任何记录 |
| D04 | controller 回退标签 | `"node %s %s cluster %s"` | `"node %s %s representation %s"` |
| D05 | facade 回退标签 | `"node {0} {1} cluster {2}"` | `"node {0} {1} representation {2}"` |
| D06 | 大纲视图徽标 | `"vox {cluster}"`、`"mesh {cluster}"`，位于 `hierarchy_outline.py:395/371` | 已落定（Q10），提案里写的哈希并不存在：`:418`/`:420` 处是 `"vox <index>"` / `"mesh <index>"`。这个数字就是表示索引，`pick` 接受的也是表示索引，去掉它就等于切断徽标通往命令的路径。`02_hierarchy_outliner.png` 随 ui 提交一并重新生成 |
| D07 | 大纲视图工具提示 | `"representation {0}  cluster {1}  {2} owned"` | `"representation {0}  index {1}  {2} owned"` -- 否则整句会读成 "representation ... representation" |
| D08 | `model._fill_voxel_space` 的拒绝文本 | "cluster %d is claimed by both a leaf and an internal node"、"node %d references voxel cluster %d, past the cluster count %d"、"node %d voxel range [%d, %d) is outside the voxel cluster index array" | 形状相同，`cluster` -> `representation`、`voxel cluster` -> `voxel representation` |
| D09 | `model.HierarchyIndex.space_name` 的拒绝文本 | "cluster %d is not referenced by any node, so its space is unknown" | "representation %d is not referenced ..." |
| D10 | `resource.load` / `_check_*` 的拒绝文本 | "cluster index %d out of range 0..%d"、"node %d references mesh cluster %d"、"cluster %d references decode info %d" | "representation index %d out of range 0..%d"、"node %d references mesh representation %d"、"representation %d references decode info %d" |
| D11 | `resource.geometry` 的缓存/解码拒绝文本 | "cluster %s counts %d bricks ..."、"cluster %s material ranges [%d, %d) exceed ..." | `cluster` -> `representation` |
| D12 | renderer/controller 提示 | "geometry upload failed for cluster %d: ..."、"cluster %d filter needs atreeviewer.render.channels" | "... for representation %d ..."、"representation %d filter ..." |
| D13 | 调试叠加层提示 | "cluster_bounds: %d draws have no usable box"、"cluster_bounds: no resolved draw to bound"、"selection_hull: none of %s matches a cluster or node"、"selection_hull: no selection, hulling every cluster" | `representation_bounds:` / "... matches a representation or node" / "... hulling every representation" |
| D14 | `ui/viewport_tab.py` 调试层菜单 | 图层列表由控制器提供，菜单照着这份列表构建，所以 B03 会连带改掉菜单收到的条目文本。`facade_value(facade, ("debug_layers_offered", "debug_layers"))` 这个元组不指称任何已退役的拼写，**不是** C-note 的实例（见同一处的范围行） | `representation bounds` |
| D15 | 着色器注释 | `common.wgsl:67` 的 "// 0 = part, 1 = assembly"、`:66` 的 "// cluster lod error, voxel box size"、`:75` 的 `cluster: i32`、`:550`、`:640`；`voxel.wgsl` 与 `voxel_compute.wgsl` 的头部注释（快照处 `render/shaders/` 下共 24 个需处理命中） | **全部落定于 `93b3663`**：`common.wgsl:76` 现在是 `// lane 21: 0 = local, 1 = assembly`，`:75` 是 `lod_error` 那条 lane（"voxel box size"），`:84` 是 lane 29 上的 `representation_index: i32`；`atreeviewer/render/shaders/` 下的七个程序里，`cluster` 或 `part` 的任何拼写如今都是 0 个命中。本行原本要保护的那处英文动词用法已通过改写消掉，并未新增保留条目：快照里 `:623` 处那句 "t > 1 clusters the normals"，如今在 `:632` 处已改写成 "t > 1 pulls the normals together on the axis"，所以着色器不需要 `keep:english` 行 |
| D16 | `docs/FORMAT.md` 第 6 节 | 在 `c04c55f` 处曾为 "Spaces: part versus assembly" | **已在 `1d55246` 改题**为 "Spaces: what a representation lives in" -- 保留这个标题（W5），并在 dev1 落定 A09 之后，确保正文用 `local` / `assembly` 写出这两个取值，同时附上唯一带 W3 标记的那句构建方句子。扫描器在 4d19774 报告这个文件有 154 个命中，其中 100 个以构建方名称或字节为准保留（W2/W4/Q2），剩下的 54 个 -- 43 个标识符形状、11 处正文表述 -- 留给 dev8 负责的措辞流程处理 |
| D17 | `docs/FORMAT.md` 第 4 节标题 | `### PackedInstance (56 bytes)` | 这些标题带着已发布的尺寸和构建方的结构体名：`### PackedInstance (52 bytes)`；表示记录则是 56 字节，每个表示一行。这正是 W2 的用意；按 W8，标题主语仍是构建方的结构体名，因为第 4 节讲的是字节。各小节内部面向查看器的那句话只用 `representation` |
| D18 | `docs/CONTRACT.md` | `tools/_rename.py` 中 229 个命中，其中 215 个需处理（150 处正文表述、65 个标识符形状），分布在 203 行上；裁定 10.1（键冻结）、10.6（同级键规则）、10.12、10.67、10.71 引用了这些键 | 按 W6 改用查看器词汇；键清单跟随 B06/B17/B27/B28。A0 冻结这个文件：改动按裁定编号逐项落地，所以这 203 行里哪些要动，由第 6.11 项的第 2 条决定，不做一次性清扫 |
| D19 | `README.md` | 含 `cluster` 的有 19 行，包括出现 `"clusters": 9`、`"cluster": 7`、`"cluster_summary"`、`"voxel_cluster": null` 的字面 JSON 样例，还有 3.1 的需求行 "mesh clusters and voxel clusters" | JSON 样例跟随 B；需求行 3.1 改为 "mesh representations and voxel representations" -- 而 `tests/test_static_rules.py::test_the_readme_matrix_mirrors_the_map_row_for_row` 逐字比较 README 与 `REQUIREMENT_MAP`，所以 README 和映射表必须放进同一个提交一起改 |
| D20 | `docs/ARCHITECTURE.md` | 含 `cluster` 的有 15 行 | 按 W6 走词汇流程 |

--------------------------------------------------------------------------------
## 3. 退役之后的公开 API

下面三节的写法可以直接照抄进代码。签名沿用代码库中既有的 python 3.10 注释风格。
除非以 `_` 开头，列出的每个名称都是公开的。

### 3.1 `atreeviewer.core.resource.AtreeResource`

```
# structure
node_count() -> int
representation_count() -> int                     # was cluster_count
instance_count() -> int                           # unchanged

is_leaf(node: int) -> bool
node_children(node: int) -> List[int]
node_instance(node: int) -> Optional[int]
node_mesh_representation(node: int) -> Optional[int]
node_voxel_representations(node: int) -> List[int]
node_transform(node: int) -> np.ndarray           # representation -> assembly rows 0..2 lifted to 4x4

representations(node: int) -> List[RepresentationId]
default_representation(node: int) -> Optional[RepresentationId]

# one representation, addressed by its row
representation(index: int) -> np.void
is_voxel_representation(index: int) -> bool
representation_space(index: int) -> str           # SPACE_LOCAL or SPACE_ASSEMBLY
decode_info(index: int) -> np.void
material_ids_of_representation(index: int) -> np.ndarray
geometry(index: int) -> Geometry
clear_geometry_cache() -> None

# ownership (section 3.3)
representation_nodes(index: int) -> List[int]
representation_owner_node(index: int) -> Optional[int]
representation_owner_instance(index: int) -> Optional[int]

# summaries
summary() -> Dict[str, object]
node_summary(node: int) -> Dict[str, object]
representation_summary(rep: Union[RepresentationId, int]) -> Dict[str, object]
to_json(indent: Optional[int] = None) -> str
```

删除且无替代：`part_of_mesh_cluster`、`instance_of_cluster`、`cluster`、
`cluster_space`、`cluster_count`、`cluster_summary`、`is_voxel_cluster`、
`material_ids_of_cluster`、`node_mesh_cluster`、`node_voxel_clusters`、
`_part_ids`、`builder_version`；公开属性 `clusters` 与 `voxel_cluster_indices`
也在删除之列（行表改为 `representation_rows`，见 9.3 节；索引流改为
`voxel_representation_indices`）。

`AtreeResource.representations` 仍是按*节点*取的形式，`representation(index)` 仍
是按*行*取的形式。一个接受节点、一个接受索引，这一对读起来没有歧义；1.4 里的简短
语域正是为此而设。ndarray 本身叫 `representation_rows`，不叫 `representations`，
依据是 9.3 记录的第 3 条：载荷已把槽位 4 称作 `representations`，若再在同一个对
象上挂一个与方法恰好同名的读取器属性，那正是本契约要消除的那种歧义。

### 3.2 `atreeviewer.core.model`

```
SPACE_LOCAL: str = "local"                        # Q1, ruled. Was SPACE_PART = "part"
SPACE_ASSEMBLY: str = "assembly"                  # unchanged
KIND_MESH: str = "mesh"
KIND_VOXEL: str = "voxel"

RepresentationId(node: int, representation_index: int, kind: str, label: str,
                 lod_error: float = 0.0)
    .is_voxel -> bool

Geometry(representation_index: int, kind: str, space: str, lod_error: float,
         positions, indices, normals, tangents, colors, uv_sets,
         element_material, voxel_size, bounds, brick_counts, voxel_brick_index,
         brick_origin, brick_extent, voxel_ndf)
    .vertex_count -> int
    .brick_count -> int
    .is_voxel -> bool
    .to_info() -> Dict[str, object]

HierarchyIndex(nodes, representations, instances, voxel_representation_indices)
    .node_count, .representation_count, .leaf_mask
    .representation_is_voxel, .representation_space
    .representation_owner_node, .representation_owner_instance
    .space_name(representation_index: int) -> str
    .node_voxel_representations(node: int) -> List[int]
    .representations(node: int) -> List[RepresentationId]

HierarchyProjection(nodes, representations, voxel_representation_indices=None)
    ... node_at_row, row_of_node, depth, parent_row, child_indptr, child_rows,
        subtree_size, leaf, interior, root_rows, max_depth            # unchanged
    .rep_kind            (uint8 per row, REP_* -> REP_KIND_NAMES)     # unchanged
    .rep_index           (uint32 per row, K_INVALID_INDEX when absent)
    .reps_own, .reps_subtree, .triangles_own, .triangles_subtree,
      .voxels_own, .voxels_subtree, .elements_own, .elements_subtree  # per row
    .representation_triangles, .representation_voxels,
      .representation_bricks, .representation_elements,
      .representation_is_voxel                                        # per representation row
    .subtree_rollup(values), .subtree_rows(row), .children(row),
      .descendants(row), .ancestors(row), .rep_kind_name(row)
```

`HierarchyIndex.cluster_owner_nodes` 有意没有沿袭成同样形状的数组 -- 实测代价见
3.3 的 Q3。

### 3.3 取代 `part_index` 缺口的归属查询

构建器用 `instances["part_index"]` 回答“这是哪个源网格？”。随包发布的实例记录里
没有这一列，于是唯一如实的答案只剩一个：“哪些节点引用了表示表的这一行”，其余一切
判断都从这个答案推出来。下面三个成员按开销递增：

```
def representation_nodes(self, index):
    # type: (int) -> List[int]
    """Every node that references this representation, ascending node id.

    A mesh representation and a leaf's voxel representations are shared by every
    leaf that draws that source surface, so this list normally has one entry per
    instance of it. An internal node's own voxel proxy is referenced once. Empty
    when the tree never reaches the row, which is a file the reader still loads
    but reports through representation_owner_node as None.

    Built once at load time as a CSR over node["mesh_representation_index"] and
    the node["voxel_index_offset", +count) spans of voxel_representation_indices.
    """

def representation_owner_node(self, index):
    # type: (int) -> Optional[int]
    """min(representation_nodes(index)), None when the row is unreferenced.

    This is what part_of_mesh_cluster's caller actually wanted: one stable node id
    for a representation shared by several leaves. Lowest, not first-seen, so the
    answer is stable across loads and across a reordered payload. The old method's
    docstring already promised the lowest numbered owning leaf; only the part half
    of the name was ever about the file.
    """

def representation_owner_instance(self, index):
    # type: (int) -> Optional[int]
    """The instance row of representation_owner_node(index), None when that node
    carries no instance.

    instance_of_cluster filled this for mesh representations only, because
    PackedInstance was reached through part_index. Here the owner is a node in all
    cases, so the answer is uniform: an internal node has no instance and returns
    None, which is the correct statement about a BVH proxy rather than a gap.
    Q4 records the behaviour change.
    """
```

**Q3 接受，开销也已经实测。** 顾虑在于 `representation_nodes` 要在加载期做一次
CSR 遍历，而这条路径的耗时是硬性锁定的。这一轮在本 worktree 的容器层与模型层上，
重新测了四个随包发布的资产，取 20 次中的最优，`py` 3.13：

| 档位 | 节点 | 表示 | 引用配对 | CSR 遍历 | 读取 + 数组视图 |
| --- | --- | --- | --- | --- | --- |
| A | 2367 | 1231 | 8473 | 0.305 ms | 54 ms |
| B | 1579 | 837 | 5488 | 0.176 ms | 53 ms |
| C | 1240 | 639 | 4044 | 0.139 ms | 9 ms |
| D | 296 | 167 | 925 | 0.048 ms | 7 ms |

这次遍历就是给 `(row, node)` 配对做一次 `lexsort`，再加一次 `bincount` 和一次
`cumsum`（`model.py:_build_owner_index` `:555-564`）。输入量就是配对数：叶节点每
个算一条，每个区间读到的体素索引条目再每条算一条 -- A 上是 8473，即 1181 个网格
配对加上 7292 个索引条目。这个开销相当于资产 A 加载耗时的 0.57 %，比 selftest 时
限护栏里的噪声还低两个数量级（契约 10.8 给出 delivered 50 s、full 120 s）。内存
也只需一条 8473 项的 uint32 数组，外加一个 1232 项的 int64 `indptr`，在 A 上约
44 KB。资产规模不会增长 100x，所以两个成员都发布；`representation_owner_node` 从
`indptr` 推出，不另存一份缓存：一个结构回答两个问题。

**Q4 接受，并作为契约记录下来。** 旧的 `instance_of_cluster` 只给网格行填
`owner_instance`，因为实例要从 `part_index` 取得；新的定义一律从归属节点作答。这
是行为变更，所以要写成规则而不是注释，并由 `test_core_format.py` /
`test_render_voxel.py` 断言新规则：

* NA-1. `representation_owner_node(index)` 等于
  `min(representation_nodes(index))` -- 也就是引用这一行的最小节点 id，没有任何
  节点引用它时为 `None`。跨加载、跨重新排序的载荷都稳定，绝不是“最先看到的”。
* NA-2. `representation_owner_instance(index)` 给出这个节点的实例，归属节点不带
  实例时为 `None`。也就是说，内部节点的体素代理没有归属实例，这是对 BVH 代理的正
  确表述，而不是缺口。
* NA-3. 叶节点的体素表示现在给出这个叶节点自己的实例，旧方法在这里返回的是
  `None`。那种不对称本是 `part_index` 的产物，随 `part_index` 一起退役。
* NA-4. 两个答案都不对外发布。读它们的是 `representation_summary`、大纲视图的工
  具提示和验收清单；没有任何通知会带上它们（10.77）。
* NA-5. 裁定编号：下次触及 10.2 的键冻结时，要在 `docs/CONTRACT.md` 里新增一条条
  目。编号由 leader 指定，不要假定就是 10.78 或更高。

拒绝规则（实质未变，D08/D09）：叶节点和内部节点同时认领一个表示时，仍报
`AtreeFormatError`，因为这个表示的空间会有歧义。越界的
`mesh_representation_index` 或体素区间照样拒绝，而不是过滤掉。

`summary()["parts"]` 与 `node_summary()["part"]` 直接删掉，不做改写。调用方若想
知道“这个资产里有多少个不同的源表面”，就用 `summary()["mesh_representations"]`；
现有的网格/体素划分已经把这个数算好了。也不打算再从 `representation_nodes` 导出
一个计数。

### 3.4 `atreeviewer.cli`

`protocol.py` 是对外用词的唯一来源：`DEBUG_LAYERS` 新增 `representation_bounds`
（B03）；`COMMANDS` 的描述按 B24/B25 改动；**不**为表示索引的拼写另设模块常量，
因为 `pick` 已经用 `_match_representation` 解析纯数字。

`controller.py` 本轮改完之后的公开成员：

```
representation_summary(index: int) -> Dict[str, Any]
chosen_representation(node: int) -> Optional[int]
available_channels(representation_index: Optional[int] = None) -> List[str]
describe(node: Optional[int] = None, ref: Any = None) -> Dict[str, Any]
node_row(node: int) -> Dict[str, Any]
representations(node: int) -> List[Dict[str, Any]]
```

`_fallback.py`（dev6）逐成员镜像 `AtreeResource`，两边的名字完全相同 -- 因为
`test_static_rules.py::test_owner_member_names_in_the_cli_cannot_grow` 会比对
fallback 与归属方的接口面。

### 3.5 `atreeviewer.render`

```
geometry.pack_draw_params(..., rep_index: int = -1, ...)   # lane 29
geometry.RenderItem(geo, node, representation_index, ...)
geometry.GpuGeometry(representation_index, ...)
geometry.transform_for(resource, node: int, representation_index: int)
channels.representation_is_voxel(resource, index: int) -> bool
channels.map_presence(resource, representation_index: Optional[int] = None)
channels.available_channels(resource, representation_index: Optional[int] = None)
channels.describe_channels(resource, representation_index: Optional[int] = None)
debug_overlay.REPRESENTATION_BOUNDS  # layer id, was "cluster_bounds"
```

**Q2 取消了第 1 轮的豁免。** 过去写在这里的那段话保留了记录字段的拼写
（`num_tris`、`lod_error`、`flags`、`decode_info_index`，……），理由是它们属于构
建器的名字，归 W2/W4 管辖。用户推翻了这一点。那句话当时受纯 ASCII 规则约束，只能
以译文出现在本文档里：“完整且严格地应用这次改动 -- 落盘的名字也要改”。所以现在的
规则是：

* **只要查看器侧的名字提到了已退役词，一律都要改，哪怕它是在给文件段落或记录字段
  命名**：`ARRAY_NAMES` 的槽位 3 和 4（A01/A02）、`array_dtypes()` 的键，还有读
  取这些槽位与键用到的每一处 `views["clusters"]` / `row["mesh_cluster_index"]`
  下标（A07、A91b、A122/A124）。
* **不含已退役词的名字不受牵连。** `num_tris`、`num_voxels`、`num_bricks`、
  `lod_error`、`position_offset`、`attribute_offset`、`attribute_stride`、
  `brick_offset`、`material_index` 一律原样保留：它们只是字段名，并不是带着构建
  器字样的 `part` 或 `cluster`；擅自重命名等于无端扩大架构范围，正是本契约禁止的
  做法。`flags` 也保留，但只限于指头部那个容器标志词的场合：行上没有 `flags`，只
  有 `type`（A04）；原先网格与体素各自独立的属性列，已经收拢成上面这对
  `attribute_offset` / `attribute_stride`。如果 leader 想把整套记录词汇按查看器
  的形状重塑，那是另一份契约，要自带一张表，不是本契约的推论。
* **字节不动。** dtype 的字段名只是*偏移之上的一个标签*：numpy 按声明顺序取位
  置，读取方按 `ArraySpan.byte_offset` 切片。把 `mesh_cluster_index` 改名为
  `mesh_representation_index` 不改变任何字节、任何偏移。这正是尺寸断言保持原有数
  字的原因（W8）。每个字节是什么意思，仍以 `docs/FORMAT.md` 的 section 3 与
  section 4 为准，那两节用的是构建器的措辞。
* **两个读取方必须一起改，否则交叉检查就不再可靠。** `container.py` 与
  `_fallback.py` 各持一份自己的偏移表与 dtype 声明；扫描器会把两个文件都出现的改
  名项报为 `coupling [reader-oracle]`：`cluster_dtype`、`clusters`、
  `voxel_cluster_indices`、`mesh_cluster_index`。若某个字段两个读取方都不再读，
  两边的一致性测试就算亮绿灯，也证明不了任何事。

这些字符串属于 `rename-dtype-name` 类（105 处命中），报告里刻意与
`rename-json-key`（357）和 `rename-archive-key`（17）分列：第一类是字节上的标
签，第二类是对外契约，第三类是磁盘上的文档。

--------------------------------------------------------------------------------

## 4. 逐文件工作量

这些总数是在 `4d19774` 上跑 `py -X utf8 tools/_rename.py` 实测出来的：脚本打印的
就是本节引用的数字，`--selfcheck` 的用例列表则把产出这些分类的判定固定下来。第 1
轮写本节时只 grep 两个词，再靠眼睛读结果；第 2 轮有分词器、有白名单，每个命中都
带一个处置，所以这些数字是数出来的。基线也动了（`c04c55f` -> `4d19774`），方法随
之改变，因此第 1 轮的 2263 行 / 2916 个词元与下面任何数字都不可比，这里也不复
用。

**3443 处命中需要动作，分布在 49 个文件的 2851 个不同行上。** 为完整起见，这里也
列出未筛选的总数 -- 65 个文件共 4553 处命中，其中 1110 处在白名单里。不过本文档
每编辑一次，这些总数就会漂移几处命中，因为扫描器把 `docs/NAMING.md` 和
`tools/_rename.py` 算成自己那张表上的 `keep:naming-table` 行。需动作的数字不会漂
移：这两个文件里没有一行可改。下面的每个数字都与那 3443 出自同一次运行。

列：**需动作** = 需要改的命中；**行数** = 会改到的不同行数；**标识符** =
`rename-identifier` + `rename-hidden-identifier` + `rename-dtype-name`；**键** =
JSON 键 + 归档键 + 空间取值；**删除** = 符号删除 + 兼容读取方；**文案** = 用户
可见字符串；**文字** = 注释 + docstring + 文档措辞；**保留** = 白名单里的命中。

| 文件 | 需动作 | 行数 | 标识符 | 键 | 删除 | 文案 | 文字 | 保留 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `tests/test_core_format.py` | 628 | 457 | 482 | 65 | 18 | 32 | 31 | 5 |
| `tests/test_channels_synthetic.py` | 249 | 188 | 183 | 33 | 4 | 20 | 9 | 0 |
| `atreeviewer/cli/_fallback.py` | 233 | 196 | 139 | 10 | 1 | 22 | 61 | 19 |
| `docs/CONTRACT.md` | 215 | 203 | 65 | 0 | 0 | 0 | 150 | 14 |
| `atreeviewer/core/resource.py` | 208 | 156 | 144 | 9 | 5 | 17 | 33 | 1 |
| `atreeviewer/core/model.py` | 187 | 159 | 120 | 8 | 5 | 11 | 43 | 5 |
| `atreeviewer/cli/controller.py` | 172 | 131 | 95 | 35 | 1 | 8 | 33 | 5 |
| `tests/test_cli_end_to_end.py` | 165 | 127 | 75 | 61 | 1 | 19 | 9 | 5 |
| `tests/test_render_voxel.py` | 162 | 144 | 71 | 26 | 0 | 21 | 44 | 7 |
| `tests/fixtures/synth_atree.py` | 157 | 121 | 90 | 26 | 3 | 7 | 31 | 7 |
| `atreeviewer/ui/facade.py` | 145 | 116 | 79 | 37 | 3 | 1 | 25 | 2 |
| `tests/test_render_channels.py` | 116 | 116 | 78 | 2 | 0 | 8 | 28 | 1 |
| `atreeviewer/render/geometry.py` | 73 | 66 | 25 | 5 | 0 | 10 | 33 | 5 |
| `tests/test_material_columns.py` | 63 | 61 | 34 | 9 | 0 | 6 | 14 | 0 |
| `docs/FORMAT.md` | 54 | 39 | 43 | 0 | 0 | 0 | 11 | 100 |
| `atreeviewer/render/renderer.py` | 53 | 49 | 15 | 0 | 1 | 1 | 36 | 4 |
| `atreeviewer/ui/hierarchy_outline.py` | 47 | 39 | 28 | 8 | 0 | 1 | 10 | 12 |
| `tests/fixtures/synth_assets.py` | 47 | 34 | 18 | 8 | 16 | 0 | 5 | 1 |
| `atreeviewer/render/channels.py` | 44 | 39 | 27 | 2 | 0 | 0 | 15 | 2 |
| `atreeviewer/render/debug_overlay.py` | 42 | 41 | 8 | 6 | 0 | 2 | 26 | 0 |
| `tests/test_ui_app.py` | 41 | 39 | 22 | 9 | 0 | 3 | 7 | 7 |
| `tests/test_render_debug.py` | 38 | 38 | 10 | 11 | 0 | 4 | 13 | 1 |
| `tests/test_format_synthetic.py` | 36 | 29 | 20 | 13 | 0 | 2 | 1 | 0 |
| `atreeviewer/render/voxel_compute.py` | 32 | 31 | 8 | 2 | 0 | 5 | 17 | 3 |
| `atreeviewer/render/voxel.py` | 29 | 29 | 7 | 0 | 0 | 10 | 12 | 2 |
| `tests/test_ui_docks.py` | 29 | 29 | 9 | 13 | 0 | 2 | 5 | 6 |
| `tools/visual_acceptance.py` | 29 | 28 | 9 | 17 | 0 | 0 | 3 | 5 |
| `atreeviewer/render/_fake.py` | 28 | 27 | 14 | 7 | 0 | 0 | 7 | 2 |
| `README.md` | 23 | 22 | 8 | 0 | 0 | 0 | 15 | 4 |
| `atreeviewer/core/container.py` | 16 | 15 | 11 | 0 | 0 | 0 | 5 | 9 |
| `docs/ARCHITECTURE.md` | 16 | 16 | 2 | 0 | 0 | 0 | 14 | 2 |
| `atreeviewer/render/shaders/voxel_compute.wgsl` | 13 | 13 | 0 | 0 | 0 | 0 | 13 | 1 |
| `atreeviewer/render/shaders/voxel.wgsl` | 6 | 6 | 0 | 0 | 0 | 0 | 6 | 0 |
| `tests/test_cli_empty_session.py` | 6 | 6 | 0 | 1 | 0 | 2 | 3 | 0 |
| `atreeviewer/core/decode.py` | 5 | 5 | 0 | 0 | 0 | 0 | 5 | 1 |
| `atreeviewer/render/shaders/common.wgsl` | 5 | 5 | 1 | 0 | 0 | 0 | 4 | 1 |
| `tests/test_static_rules.py` | 5 | 5 | 0 | 4 | 0 | 0 | 1 | 15 |
| `atreeviewer/cli/protocol.py` | 4 | 4 | 1 | 1 | 0 | 2 | 0 | 6 |
| `tests/harness.py` | 4 | 4 | 4 | 0 | 0 | 0 | 0 | 4 |
| `tests/selftest.py` | 4 | 4 | 2 | 1 | 0 | 1 | 0 | 6 |
| `tests/test_cli_vram_pressure.py` | 4 | 4 | 0 | 0 | 0 | 1 | 3 | 2 |
| `atreeviewer/render/device.py` | 2 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |
| `atreeviewer/ui/main_window.py` | 2 | 2 | 0 | 0 | 0 | 0 | 2 | 3 |
| `atreeviewer/_deps.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 |
| `atreeviewer/core/materials.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 3 |
| `atreeviewer/render/background.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 0 |
| `atreeviewer/ui/dock_manager.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 2 |
| `atreeviewer/ui/status_text.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 9 |
| `atreeviewer/ui/viewport_tab.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 5 |
| `docs/NAMING.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 461 |
| `tools/_rename.py` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 104 |
| `docs/v4_gaplist.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 141 |
| `docs/order_impact.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 33 |
| **合计** | **3443** | **2851** | | | | | | **1110** |

未列出的文件，两个词都没有命中。那四个需动作数为 0 的行是刻意列出的：它们是下一
轮*不得*编辑的文件。`docs/NAMING.md` 和 `tools/_rename.py` 分别是这张表与扫描器
（W7），`docs/v4_gaplist.md` 和 `docs/order_impact.md` 是第 1 波的排查记录
（section 7）。`NAMING.md` 与 `_rename.py` 两行里的保留计数是会变的数字 -- 这张
表越长，这两个计数就越大。门禁正是因此按名字而不是按数量排除这些文件，本文档别处
也不把这两个计数当作目标引用。

### 处置方式

| 处置 | 命中 | 占比 | 小节 | 这一类的代价 |
| --- | --- | --- | --- | --- |
| `rename-identifier` | 1794 | 39.4 % | 2.A | 新名定下后就是机械操作 |
| `rewrite-docstring` | 395 | 8.7 % | 2.D | 要读，而不是搜 |
| `rename-json-key` | 353 | 7.8 % | 2.B | 每个键都要找出使用方 |
| `rename-archive-key` | 17 | 0.4 % | Q8 | 一个清单键及其断言 |
| `rename-message` | 218 | 4.8 % | 2.D | 字符串本身与断言它的测试 |
| `rewrite-comment` | 203 | 4.5 % | 2.D | 要读 |
| `rewrite-doc-prose` | 190 | 4.2 % | W1..W7 | 要读 |
| `rename-dtype-name` | 105 | 2.3 % | Q2 | Q2 这一类；没有字节移动 |
| `rename-space-value` | 59 | 1.3 % | Q1 | 取值、常量、每一个分支 |
| `delete-symbol` | 55 | 1.2 % | P1/P3 | 用到它的测试也随之而去 |
| `rename-hidden-identifier` | 51 | 1.1 % | hidden | 单处命中风险最高 |
| `delete-compat-reader` | 3 | 0.1 % | Q5 | 两行的删除 |
| `keep:naming-table` | 565 | 12.4 % | W7 | 本来就没有代价 |
| `keep:forensic-report` | 174 | 3.8 % | scope 7 | 无 |
| `keep:english` | 162 | 3.6 % | P4 | 无，但要复核 |
| `keep:upstream-name` | 132 | 2.9 % | W2/W4 | 无 |
| `keep:forensic-probe` | 60 | 1.3 % | scratch | 无 |
| `keep:byte-authority` | 17 | 0.4 % | Q2 | 无 |

汇总成撰写计划用的分组：**标识符改名 1899（41.8 %）**、**键与取值 429（9.4 %）
**、**隐藏标识符 51（1.1 %）**、**删除 58（1.3 %）**、**用户可见文本 218（4.8
%）**、**注释、docstring 与文字 788（17.3 %）**、**保留 1110（24.4 %）**。

那张表有两种读法，每种都会改变下一轮的规划方式。

* **标识符工作占不到一半。** 788 处命中是注释、docstring 与文档文字，另有 218 处
  是用户可见字符串：合计起来，需动作集合里有 29.3 % 靠查找替换解决不了，只能靠阅
  读。只改名的清扫能通过自己的 grep，却满足不了本契约。
* **风险最高的一类恰好数量最少。** 51 处 `rename-hidden-identifier` 命中把标识符
  的名字写在字符串里 -- `getattr(projection, "rep_cluster")`、
  `if "mesh_cluster_index" in settable`、键别名元组。AST 改名和带词边界的 sed 都
  看不见它们；每一处都是静默退化，不会抛异常。
  `py tools/_rename.py rename-hidden-identifier` 会连同所在行列出全部 51 处；
  `--selfcheck` 固定住要匹配的两种形式，让日后的编辑无法悄悄停掉检测。

### 范围

* **产品代码（`atreeviewer/`，含着色器）**：898 行上分布着 1352 处需动作命中，涉
  及 27 个文件。最集中的是 `_fallback.py` 233、`resource.py` 208、`model.py`
  187、`controller.py` 172、`facade.py` 145。
* **测试（`tests/`）**：1177 行上有 1754 处需动作命中，涉及 17 个文件 -- 这是改
  动中最大的一块，也是变绿之后唯一没有运行期风险的一块。仅 `test_core_format.py`
  一个文件就是 628 处。
* **文档**：258 行上有 285 处命中，另有 `README.md` 22 行上的 23 处。其中
  `docs/CONTRACT.md` 的 215 处属于**冻结文本**（A0）：契约只按裁定编号变更，不按
  改名清扫变更，所以本轮的契约归属方必须说明那 203 行里哪些要动（6.11 第 2
  项）。`README.md` 的 23 处与 `docs/ARCHITECTURE.md` 的 16 处确实要改，而
  `tests/test_static_rules.py` 逐行镜像着 README 的行（D19）。
* **工具**：28 行上 29 处命中，但这是陷阱而非工作量。仓库里全部 17 处
  `rename-archive-key` 命中都是 `tools/visual_acceptance.py` 中的
  `parts_lost_below`，那是 C06/C06b（Q8），确实要改。白名单刻意把 `tools/` 的探
  针保留为 `keep:forensic-probe`：它们有意引用已退役的拼写，改名会销毁证据。这一
  行在接受审计的那个提交上数到的四个文件是 `tools/_order_scan.py`（18）、
  `tools/_v4survey.py`（26）、`tools/_nvdata.py`（11）和 `tools/_nvab.py`（3）。
  当前代码库里只剩 `tools/_order_scan.py`；它现在读 format 5 头部，凭自身理由就
  属于该类，留存的 `tools/_mip_scan.py` 与 `tools/_scan.py` 亦然。另外三个连同
  format 4 探针已在 `c1a2a01` 删掉，所以那三个计数只是本表所依据的那次烘焙留下的
  记录，在这里已无从重新推导。本 worktree 的 `tools/` 里没有任何脚本把已退役词的
  出现次数统计成强制基线，所以第 1 轮针对静态基线计数器提出的警告在这里没有作用
  对象：当前代码库里并不存在这样的计数器，只有某次合并把
  `check_static_baselines.py` 带进来时才适用。

### 真正决定提交切分的是耦合

`py tools/_rename.py --pairs` 会列出这些组。一个耦合组，就是同一代码类里共用同一
个已退役拼写的一组文件；**整组必须放进同一个提交，因为两个读取方之间的一致性测试
比的是名字 -- 两个只改了一半的读取方会彼此一致，却都是错的。**

* **[reader-oracle] -- 4 个名字，`atreeviewer/core/container.py` +
  `atreeviewer/cli/_fallback.py`**：`cluster_dtype`、`clusters`、
  `mesh_cluster_index`、`voxel_cluster_indices`。这就是数组名表，oracle 与容器各
  存一份副本（A91b）。任务点名要处理的就是这一组：只在一个文件里改名，交叉验证会
  以错误的理由变绿。
* **[reader-oracle-fixture] -- 10 个名字，两个读取方 +
  `tests/fixtures/synth_atree.py`**：再加上 `cluster`、`cluster_flag_voxel`、
  `cluster_space`、`mesh_clusters`、`part`、`voxel_clusters`。fixture 写出的字节
  正是两个读取方要读的内容，所以它必须和两个读取方放进同一个提交，不能留到之后的
  提交。
* **[core-surface] -- 23 个名字，`resource.py` + `model.py` + `_fallback.py`**：
  访问器接口面（`cluster_count`、`is_voxel_cluster`、`material_ids_of_cluster`、
  `node_voxel_clusters`、`instance_of_cluster`、`space_part`、
  `mesh_owner_part`、`node_mesh_cluster`、`_check_cluster`，……）。三个文件放进一
  个提交，否则模型首次构建投影时就会崩掉。
* **[cli-ui-keys] -- 7 个名字，`controller.py` + `facade.py` +
  `tools/visual_acceptance.py`**：`chosen_cluster`、`cluster`、
  `cluster_space`、`clusters`、`mesh_cluster`、`part`、`voxel_clusters`。对外的
  键和针对这些键的断言要一起改（B05、B06..B20）。
* **[doc-mirror] -- 1 个名字，`README.md` + `tests/test_static_rules.py`**：
  `cluster`。这一组很小，但它解释了为什么 README 和静态镜像必须跟所记录的 CLI 词
  元进同一个提交（D19）。

下面是涉及文件数最多的单个名字；每个名字不管出现在哪里，都各自占一个提交：
`cluster` 33、`part` 27、`clusters` 20、`cluster_space` 14、`mesh_cluster_index`
13、`voxel_clusters` 10、`mesh_cluster` 10、`cluster_summary` 10、
`voxel_cluster_indices` 9、`is_voxel_cluster` 9、`node_voxel_clusters` 8、
`material_ids_of_cluster` 8、`cluster_count` 8、`part_index` 7、`mesh_clusters`
7。

### 总数掩盖的风险

* **WGSL <-> CPU。** `DrawParams` 按位置打包进 32 个槽位：
  `atreeviewer/render/geometry.py:823-892` 从 `space` 写 `view[21]`，从
  `cluster` 写 `view[29]`。改 WGSL 字段名和 `pack_draw_params` 的关键字毫无代
  价；一旦挪动槽位就不是了。128 字节的尺寸和 32 个槽位的数量在别处有断言，所以这
  次改名只动名字，断言保持原有数字。扫描器证实了第 1 轮的更正：全部 24 处着色器
  需动作命中都是 `rewrite-comment`，因为眼下没有任何着色器语句解引用
  `.cluster`。
* **用字符串点名的成员。** AST 改名之所以不够用，原因全在这 51 处
  hidden-identifier 命中：`getattr(projection, "rep_cluster")`、
  `if "mesh_cluster_index" in settable`，还有键别名元组 -- 它们全都在字符串内部
  点出标识符的名字。`tests/test_static_rules.py` 也属于同一类：它从源码文本里读
  出常量名，所以它的字符串字面量必须和重命名这些常量的提交一起改。
* **测试预算。** `tests/selftest.py` 对 delivered 档强制 50 s 实际耗时，对 full
  档是 120 s（契约 10.8）。改名不增加运行期工作，但
  `tests/fixtures/synth_atree.py` 有 157 处需动作命中，是最可能改变 fixture 构建
  时长的文件。要在 fixture 那个提交之后重测 delivered 档，不要等到最后一个提交。
* **`check_ascii`。** `tests/test_static_checks.py::test_everything_is_ascii` 跑
  的就是 `tools/check_ascii.py`，它覆盖 `.md` 文件，所以本文档当初写下时同样必须
  保持纯 ASCII；如今豁免只给 `README.md` 与 `docs/` 之下的中文文档，其余路径照旧
  逐字节要求 ASCII。正因如此，3.5 里引用 Q2 裁定用的是译文，而不是原始措辞。
* **基线曾经无法载入一个资产。** `atreeviewer/core/model.py` 一度用
  `instances["part_index"]` 索引实例行，但已发布的实例记录根本没有这个字段，于是
  `AssetModel` 在加载器内部抛出 `ValueError`；同一轮里更早那次提交的
  `core/resource.py:760` 又读了一个已发布头部没定义的字段。两者都已处置：产品代
  码里没有任何地方读取这两个名字，剩下的两处提及只是解释这次删除的文字
  （`resource.py:802-805`）。因此串行改名不只靠格式与 oracle 测试验证，还要靠真
  实加载一个资产 -- 2026-12-13 的重读把四个已发布文件分别经 `core/resource.py`
  和经 `cli/_fallback.py` 各载入一遍，两条路径都得到了 section 2 的计数。规则 6
  把它们排在最前，闭合它们的链条记录在 9.1。

--------------------------------------------------------------------------------
## 5. 改名的机械规则

这些规则之所以存在，是因为一次 3000 行的改名不会明显报错，只会有一半悄悄通过。下
面每个计数都出自 `4d19774` 上的 `py -X utf8 tools/_rename.py`。Section 9 记录了
同一配方在第 3 轮交付上重新测得的结果，也包括交付时不得不新增的两项排除和每项获
准的理由。

1. **先长后短，且绝不碰独立的词元。** 要缩短任何前缀，先把复合标识符整个重写一
   遍： `part_of_mesh_cluster`、`instance_of_cluster`、`mesh_cluster_index`、
   `voxel_cluster_indices`、`material_ids_of_cluster`、`is_voxel_cluster`、
   `cluster_summary`、`cluster_space`、`cluster_count`、`CLUSTER_FLAG_VOXEL`、
   `CLUSTER_DTYPE`、`SPACE_PART` -> `SPACE_LOCAL`（Q1：名字要改，*而且*取值也要
   改成 `"local"`，在同一次编辑里一起改完 -- 只改其中一样，静默的默认值就是这样
   留下来的）、`clusters_own`、`rep_cluster`、`cluster_bounds` -- 到这一步才轮到
   独立的 `cluster` 词元过一遍。
2. **绝不用 sed 改 `part`。** 这个已退役的词在当前代码库的普通英文里大量以子串形
   式出现：本基线实测有 128 个 `apart`、10 个 `partition`、8 个 `partial`、4 个
   `partially`、3 个 `counterpart`、2 个 `rpartition`，再加上命令切分器里的局部
   `parts` 和 `test_static_rules.py` 里 `test_id.split(".")` 这个习惯写法。扫描
   器用 `keep:english` 在 43 个文件里放行了 162 处命中；按词边界重写会把剩下的命
   中悄悄抹掉。NAMING section 1.3 已经按文件和标识符点出每一处 P1/P2 的位置，开
   工要依据的是那份清单。
3. **`cluster` 同样不能当作子串用 sed 改。** 有两处英文把名词当动词用，必须留
   下： `atreeviewer/render/shaders/common.wgsl:623`（“t > 1 clusters the
   normals on the axis”）和 `tests/test_ui_app.py:2672`（“clustering at one edge
   of the load”）。第二处要留意，扫描器根本看不见它 -- `clustering` 不是领域
   词，所以无论 keep 与否，命中列表里都不会出现它。这个工具和 grep 的差别就在这
   里，规则 4 也因此存在。
4. **引号包住的名称单独过一遍，扫描器为此专设了一个类。** 属于
   `rename-hidden-identifier` 的 51 处命中，都在字符串里点出标识符的名字：
   `getattr`/`hasattr`/`setattr` 这一族，还有形如
   `if "mesh_cluster_index" in settable` 的成员测试。跑
   `py tools/_rename.py rename-hidden-identifier` 打印这些命中时，会连所在行一起
   给出。此后 `grep -rn '"cluster\|"part\|_cluster\|_part'` 必须只返回 P4 的文
   字。
5. **验收门禁。** 一次运行算作完成，当且仅当四条按顺序全部成立。

   G1 -- 产品和测试代码里不得出现 cluster 这个名词，除非是在引用构建器符号，或者
   说的是英文：

   ```
   grep -rniIE 'cluster' atreeviewer tests tools --exclude='_rename.py' \
     | grep -vE 'common\.wgsl:623|test_ui_app\.py:2672' \
     | grep -viE 'PackedCluster|PackedVoxelCluster|AssemblyTree|clusterOrder'
   ```

   这条命令在 `d34650c` 上给出 138 行：98 行来自执行器和五个 section 7 探针，这
   两类正是下面那个形式刻意去掉的；21 行在 `cli/protocol.py` 的拒绝表里，10 行在
   facade 的那张表里。还有一条排除已经失效，`common.wgsl` 在任何路径下都没有
   cluster 行。

   下面就是交付时（`66e79e3`）的运行形式，只是不含 `c1a2a01` 之后已经失效的那几
   条 exclude（配方下面的注释写出了它们的名字）。下一轮应当照此使用：

   ```
   grep -rniIE 'cluster' atreeviewer tests tools \
     --exclude='_rename.py' --exclude='_apply_naming.py' \
     --exclude='_order_scan.py' --exclude='_mip_scan.py' \
     | grep -vE 'common\.wgsl:623|test_ui_app\.py:2672' \
     | grep -viE 'Packed[A-Za-z]*|AssemblyTree|clusterOrder|clusterIndex|meshCluster' \
     | grep -viE '`[^`]*cluster[^`]*`'
   ```

   在实际运行的那个代码库上返回空。四项新增各挡一类，都对得上实际存在的命中（9.7
   数出了它们）：执行器和 `tools/` 探针做的是 section 7 的排查，报告的对象正好
   是已退役拼写，工具自己也拒绝改动它们；`Packed[A-Za-z]*`、`clusterIndex` 和
   `meshCluster` 对应字节表引用的构建器结构体与列名；最后那条过滤出自 W3 的约定
   -- 反引号里的已退役拼写是引用，不是使用。在交付时的代码库上逐级测得：只带第 2
   轮的 `--exclude='_rename.py'` 时 133 行，再排除掉执行器剩 76 行，再排除掉
   section 7 探针剩 14 行，加上这两类之后就是 0 行。配方之所以点名文件、而不是抬
   高计数阈值，原因就在那里数到的 62 行探针。那次运行还按名字排除了
   `_v4survey.py`、`_nvdata.py` 和 `_nvab.py`。这三个连同 format 4 探针已在
   `c1a2a01` 中删除，所以上面的形式也去掉了它们的标志；这里引用的分级计数，来自
   当初取数所在的代码库。

   G2 -- 任何已退役的 part 标识符都不能再留下名字：

   ```
   grep -rnIE '(^|[^A-Za-z0-9_])(part_index|add_part|mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|instance_of_cluster|SPACE_PART)([^A-Za-z0-9_]|$)' \
     atreeviewer tests tools --exclude='_rename.py'
   ```

   这条命令今天打印 31 行，全是引用或者执行器；下面那个形式才是真正的门禁。

   交付时的运行要多一条过滤，理由是 Q2，不是图省事。下面就是那条配方，去掉了
   `c1a2a01` 之后已经失效的三条探针 exclude：

   ```
   grep -rnIE '(^|[^A-Za-z0-9_])(part_index|add_part|mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|instance_of_cluster|SPACE_PART)([^A-Za-z0-9_]|$)' \
     atreeviewer tests tools \
     --exclude='_rename.py' --exclude='_apply_naming.py' \
     --exclude='_order_scan.py' --exclude='_mip_scan.py' \
     | grep -viE '`[^`]*part'
   ```

   在配方写下时所在的代码库上返回空：那里 21 行，`d34650c` 上 20 行，因为这条过
   滤用的是单反引号，而当前代码库如今把这一列引用成 `` ``part_index`` ``。这 20
   行写的都是构建器给出的列名，也就是第 3 轮任务书保护的那份字节权威依据（“C++
   的记录与格式表保持它们的拼写”）。`SPACE_PART` 不需要任何豁免：接缝 F 已经删掉
   这个常量，唯一还留下的提及在 `model.py:26`，那只是一条注释，说构建器把那个空
   间叫作这个名字，并不是常量名。交付时的那次运行同样排除了 `_v4survey.py`、
   `_nvdata.py` 和 `_nvab.py`。那些探针已在 `c1a2a01` 中删除，上面也去掉了它们的
   标志，这不改变什么 -- 这里印出的形式在 format 5 的代码库上仍然返回空。

   G3 -- 文档里出现这个已退役词时，只能用允许的形式。第一个读法是：把已发布文档
   里的每个 `Cluster` 减去构建器自己的拼写，剩下的结果就该是空的，于是

   ```
   grep -rniIE 'cluster' README.md docs/ARCHITECTURE.md docs/FORMAT.md docs/CONTRACT.md \
     | grep -viE 'PackedCluster|AssemblyTreeDefinitions|as the builder names it'
   ```

   这条命令在配方写下时所在的代码库上给出 46 行，在 `d34650c` 上给出 41 行，从来
   不为空；它指向的那条 W5 确认并不在 `docs/FORMAT.md` 里，剩下的只有
   `model.py:26`。

   那个形式早于退役清单，也不可能靠满足清单来通过：有一整节的主题就是“这些是消失
   了的拼写”，它必须把那些拼写写下来。所以交付时的门禁按反引号区分引用和使用，而
   不是按计数：

   ```
   grep -rniIE '[A-Za-z_]*[Cc]luster[A-Za-z_]*' README.md docs/ARCHITECTURE.md \
     docs/FORMAT.md docs/CONTRACT.md | grep -viE '`[^`]*cluster[^`]*`'
   ```

   2026-12-13 复读时给出 6 行（把带反引号的算进去是 51 行），9.7 逐条列出了它
   们：两行没加反引号的构建器结构体、一行元素尺寸、需求矩阵里的那句引文、README
   里的构建器归属说明，还有标记过的裁定区域里引用过时名字的那一行。
   `docs/CONTRACT.md` section 2 按已发布头部重写之后，那行已退役的头部转储就从名
   单里消失了。这条过滤刻意不区分大小写：反引号里大写的构建器常量仍然是引用，而
   区分大小写的过滤会把 `CLUSTER_DTYPE` 报成残留。

   part 标识符也照这样查一遍：

   ```
   grep -rniIE '(^|[^A-Za-z0-9_])(part_index|part_of_mesh[a-z_]*|node_part|NODE_PART_KEY|SPACE_PART|mesh_owner_part|owner_part|_part_ids)([^A-Za-z0-9_]|$)' \
     README.md docs/ARCHITECTURE.md docs/FORMAT.md docs/CONTRACT.md \
     | grep -viE '`[^`]*part'
   ```

   这条命令返回空，说明文档里不再留存没加引号的已退役标识符；`part space` 也不出
   现在那四个文件里，唯一剩下的仍是 `model.py:26`。

   G4 -- 扫描器也能校验这条门禁，它在第 1 轮并不存在：

   ```
   py -X utf8 tools/_rename.py --gate
   ```

   每个剩余命中都落在某个 `keep:` 类里时，这条命令才以 0 退出。扫描器把
   `docs/NAMING.md` 连同自己一起排除在需动作计数之外（W7），所以它在这一序列的任
   何时点都能运行，也不会把契约表算成待办的工作量。

   改名动手之前，基线已在 `4d19774` 上测得，为的是确知门禁能检出些什么：**G1
   2406 行、G2 47 行、G3 257 行、G4 49 个文件里 3443 处需动作命中。** 第 1 轮在
   `c04c55f` 上引用的是 2263 / 55 / 264；差异来自字节布局那次合并，而非测量本身
   的变化。第 3 轮交付时，同样四条配方读出的结果是 **G1 0（把探针算上是 76）、G2
   0（21）、G3 56 行中 8 行无引号、G4 60 个文件里 2039 处命中且 0 处需动作** --
   那次运行和 `d34650c` 上的复读都收录在 9.6。

   G5 -- 有意带上已退役拼写的引用都要打上标记，好让后来读这段的人直接看到说明、
   不必自己猜，也让扫描器能证明剩下的计数是刻意为之：

   ```
   py -X utf8 tools/_rename.py --all --category keep:annotated | grep ':keep:annotated'
   grep -rn 'naming:keep' README.md docs tests atreeviewer tools --include='*.py' \
     --include='*.md' | grep -v '_rename.py'
   ```

   第一条打印带注解的命中和各自的理由，第二条打印造出这些命中的标记；除了本文档
   自己的标记行，这两份列表必须一致。扫描器在第 3 轮添了两种注解形式。决策日志和
   退役清单必须把退役拼写写下来才有内容可说，而没有任何 grep 模式能把这种写法和
   一次没做完的改名区分开：以 `# naming:keep` 结尾的行（markdown 里是
   `<!-- naming:keep ... -->` 形式）属于 `keep:annotated`， `naming:keep-begin`
   / `naming:keep-end` 标记一个区域。这个类按位置界定，不按计数界定，因为在本文
   档里提到这个标记，就会给它增加一次命中，正如 W7 说到表格类那样。交付时共七
   处：三个测试名，断言某个已退役拼写*不存在*，改名会把它们静默删掉
   （`tests/test_render_channels.py:2711`、`tests/test_render_voxel.py:2422`、
   `tests/test_ui_app.py:1611`）；另有两处文档区域 -- `docs/CONTRACT.md`
   6762..6925，即裁定 10.85-10.87 的决策日志，45 处命中；`docs/FORMAT.md`
   1283..1336，即附录 B 的退役清单，29 处命中。新区域必须在 begin 行写明理由，而
   标记行本身也算已注解，所以未标记的块无法靠包在已标记的块里躲过检查。

   随后 `py tests/selftest.py` 在 delivered 档通过全部守护，
   `py -X utf8 tools/check_ascii.py` 全程通过。

6. **七个提交，按这个顺序，每个只带一个行为。** 这套切分是给下一轮定的，依据的是
   section 4 的耦合组而不是层次顺序：按层次边界切分会把 `container.py` 和
   `_fallback.py` 拆进不同的提交，而那恰恰是唯一会让交叉验证虚假通过的安排。

   | # | 提交 | 内容 | 为什么必须是这一个 |
   | --- | --- | --- | --- |
   | 1 | `fix(load): read v4 without the retired field` | **已落地并已移除**：没有任何产品站点读取 `instances["part_index"]` 或 `builder_version`，这些站点已无行可指；解释这两处的文字在 `resource.py:802-805` | 只要这些还在抛错，就没有门禁能针对真实资产运行；它们是仅有的几处站点，必须先*删除*，然后才能改其他任何东西的名字 |
   | 2 | `refactor(core): retire the container array names` | `container.py` + `_fallback.py` + `tests/fixtures/synth_atree.py`，[reader-oracle] 与 [reader-oracle-fixture] 两组里的每个名字 | 耦合：4 个和 10 个名字恰好同时出现在这三个文件里；oracle 与 fixture 写出并读回同一批字节 |
   | 3 | `refactor(core): rename the representation surface` | `resource.py` + `model.py` + `_fallback.py`，23 个 [core-surface] 名字，section 3.3 中那些 `delete-symbol` 的归属 API，以及 `tests/fixtures/synth_assets.py`（47 处命中，其中 16 处是删除 fixture 的 part 词汇） | 耦合组就是那三个文件，拆开会让模型在第一次投影构建时就崩；`__slots__` 里写的是字符串，漏掉一个，报的就是构建期的 `AttributeError`，而不是导入错误 |
   | 4 | `refactor(cli): tokens, keys and the fallback oracle text` | `protocol.py`、`controller.py`、余下的 `_fallback.py` 文案、[cli-ui-keys] 的键 | B01..B20 是对外契约；pick 词元不变（Q6），要动的只有文字和键 |
   | 5 | `refactor(ui): summary keys, badges and status copy` | `facade.py`、`hierarchy_outline.py`（47 处命中）、`atreeviewer/ui/` 的其余部分（`status_text.py`、`viewport_tab.py`、`main_window.py`、`dock_manager.py`、`theme.py`），加上 [doc-mirror] 的 README 行 | D06 的徽标文本逐字节相同（Q9/Q10）；像素基线随这个提交重新生成，而不是悄悄改掉 |
   | 6 | `refactor(render): packer keyword and shader comments` | `geometry.py`、`renderer.py`、`channels.py`、`debug_overlay.py`、`voxel*.py`、三个 `.wgsl` 文件 | 24 处着色器命中只是注释；ABI 的槽位原地不动，所以这个提交对 `pack_draw_params` 的顺序一个字节都不许改 |
   | 7 | `test+docs: assertions, manifest keys, prose and the gates` | 其余全部 `tests/`、`tools/visual_acceptance.py`（那 17 个 `parts_lost_below` 归档键，Q8）、`README.md`、`docs/ARCHITECTURE.md`、`docs/FORMAT.md` W1..W7、`docs/CONTRACT.md` 仅限裁定涉及之处 | 排在最后，因为测试是对提交 1-6 的测量；文档放在代码之后，好让措辞描述实际存在的代码。排查报告与 `tools/_` 探针一概不碰（section 7） |

   若提交 7 的测试改动掩盖了一次回归，就把它拆开：7a 管断言，7b 管文字。不要为了
   少推一次而合并两个提交。
7. **不要添加别名。** 不要 `cluster = property(representations)`，不要
   `part_of_mesh_cluster = representation_owner_node`，也不要双键读取方。Q5 对兼
   容读取方的裁定相同：删除，而不是扩展。“旧格式已退役，不做兼容”这条规则也延伸
   到名字上。

--------------------------------------------------------------------------------
## 6. Q1..Q10 的裁定，以及各自的落点

第 1 轮提出了十个问题，十个均已裁定。本节逐一记录：leader 原话的转述、裁定在本文
档中的落点、裁定给下一轮定下的承诺。除 6.11 所列，以下没有任何未决项。

| # | 裁定 | 落点 | 实测后果 |
| --- | --- | --- | --- |
| Q1 | 第一个空间取值是 **`local`**；`assembly` 保持不变。同一轮里，这项变更明确拒绝了其他任何取值。 | 1.3（P2、P2-reject）、2.A A09/A114/A115、3.1、3.2、5 规则 1 | 已落地于 `93b3663`：静默默认值没有了 -- `DRAW_SPACE_LANES`（`geometry.py:91-93`）持有两行，`normalize_draw_space`（`:842-858`）对任何其他记号抛出 `GeometryUploadError`，`draw_space_lane`（`:861-865`）是通往 lane 21 的唯一途径，`GeometryCache.upload` 则把 `:1352-1353` 两处默认为 `DRAW_SPACE_LOCAL`。`rename-space-value` 类在此报告 0 残留（`--lexicon` 不打印 `space-value` 子类）；仍用已退役记号拼写的两个位点是拒绝表条目，由 `--all` 归入 `keep:refusal-table`：`facade.py:682` 与 `fixtures/synth_atree.py:164` |
| Q2 | **完整变更，磁盘上的字段名也算在内** -- 在线名称一并变更。文档必须写明字节仍按位置排列，并由 FORMAT.md 保留构建方的名称充当权威。映射：`clusters` -> `representations`、`voxel_cluster_indices` -> `voxel_representation_indices`、`mesh_cluster_index` -> `mesh_representation_index`。 | 1.5 W8、2.A A01/A02/A06/A07、2.B B05、2.C 引言、3.5 | 105 处 `rename-dtype-name` 命中。偏移量与 `ARRAY_ELEMENT_SIZES` 数值一处都没有移动；那些断言保留取值、去掉已退役的词。两个读取器在同一个提交里一起变更（4. Coupling，A91b） |
| Q3 | 接受 CSR 开销，并附一段实测描述，写明资产规模与构建时间。 | 3.3，位于 "Q3 accepted, with the cost measured" | 一张列出 tier / nodes / representations / pairs / CSR time / read time 的表；CSR 遍历这一遍占资产 A 读取时间的 0.57 %，开销之争就此结案，而不是靠表决压制 |
| Q4 | 接受 owner-instance 的语义变更，用新增契约来书写，而不是重命名。 | 3.3（NA-1..NA-5） | 5 条断言。`representation_owner_nodes` 由 indptr 推导而来，所以列表与标量两种形式都交付。CONTRACT.md 中的裁定编号仍待分配（6.11） |
| Q5 | 删除多键兼容读取器。不做任何兼容。 | 2.C 规则 C-note | 恰好 3 处命中，两个位点都在 `atreeviewer/ui/facade.py`（`:826`、`:2949`）。代码库中有 41 个多键调用位点，提到已退役拼写的只有这两处，所以删除项数得清、规模也小 |
| Q6 | `pick` 记号按原样保留；只改正文措辞。 | 2.B B02 | 语法没有变化，所以 `test_static_rules.py` 的 README 镜像逐行不变，唯一例外是 2.B 中的键 |
| Q7 | `describe` 的顶层键是 **`representations`**。 | 2.B B16 | README 的字面示例随之变更（D19）。第 1 轮记录的 10.6 同级键解读保留下来充当理由；旁边留有一行逃生通道，以备 leader 日后改用单数形式 |
| Q8 | `parts_lost_below` -> **`rows_lost_below`**，且不新增归档版本字段。 | 2.C C06（这个键）与 C06b（不加版本字段） | 17 处 `rename-archive-key` 命中，全在 `tools/visual_acceptance.py`。旧清单直接重新生成即可，没有别处会把它们读回来 |
| Q9 | 标签字符串保持**逐字节不变**；含义改为 LOD 索引，其中 LOD0 = 最细。 | 2.D D02/D03、2.A A42（`rank` -> `lod_index`，落地于 `model.py:voxel_label` 的 `:1318`） | 标签不会引起任何像素变动。调用位点在 `atreeviewer/core/model.py:721`。排序论断本身仍归 dev7（第 7 节） |
| Q10 | 徽章保留**自己的索引**：`hierarchy_outline.py:_compose_text` `:418` 写出 `"vox 7"`，不含哈希；`pick` 也接受一个索引。 | 2.D D06、D19 | `02_hierarchy_outliner.png` 随规则 6 的第 5 个提交重新生成，提交说明会点明这一点 |

### 6.11 仍未决项，以及各自的归属方

这些不是命名问题，而是本文档无法自行产出的输入，每一项都阻塞一个特定提交。

1. **CONTRACT.md 中 NA-1..NA-5 的裁定编号**（Q4）。2.A A0 写明：契约只随裁定变
   动，不随批量清扫变动。提交 3 要引用 3.3 中的五条断言，得先给它们编好号。归属
   方：leader。
2. **哪些 CONTRACT.md 行会变动** -- 这要在合并后的 main 上定案，而非由本文档决
   定。第 3 轮的清扫取走了全部 215 处需动作命中，它们落在那次清扫数出的 203 行
   上；G4 如今不再针对任何文档立案；10.79 处仍未决的是 dev4 的那一半，不是一个名
   称。
3. **B16 背后的 `describe` 键解读。** `representations` 已裁定。记录下来的解读是
   "the key names the section that lists representation rows"。如果 leader 的本
   意是 "plural because it holds a list"，B16 只留了一行逃生通道，改起来不费分
   毫。归属方：leader，至多一句话。
4. **排查报告最终会不会重命名。** `docs/v4_gaplist.md`（在 `93b3663` 上有 104 处
   命中）与 `docs/order_impact.md`（8 处）获准记为 `keep:forensic-report`：它们
   记录的是已退役的布局，改写会摧毁证据。团队若想为了一致性重命名它们，那是范围
   变更、不是重命名，应当在门禁通过之后单独做一个提交。归属方：leader 会同
   dev5/dev7。
5. **`docs/FORMAT.md` 附录 C 的问题**归 dev8 与 leader，不在这里。本文档回答完附
   录 B（第 8 节）就到此为止。

--------------------------------------------------------------------------------
## 7. 明确不在范围内

* 头部尺寸 240 -> 168、`format_version` 3 -> 4、`ARRAY_ELEMENT_SIZES` 索引 1 56
  -> 52、`PackedInstance` 失去 `part_index`，再加上移除 `builder_version`、
  `max_cluster_bricks` 与尾部填充：这些归 dev3
  （`atreeviewer/core/container.py`）与 dev4
  （`tests/fixtures/synth_atree.py`）。已落地于 `4d19774`；本契约不重开这个议
  题，规则 6 的第 1 个提交也只移除仍在读取这个已退役字段的两个消费者。
* 体素跨度排序由粗到细还是由细到粗，还有 D02/D03 如今编码的 LOD0 即最细这一论
  断：归 dev7（`docs/order_impact.md`）。Q9 固定下来的是*字符串*，不是排序。
* 已交付资产扫描是否递归进入 `assets/yoshino_cherry_01` 的子目录：用户裁定“仅顶
  层”；`resource.find_assets` 已经按一层做 glob 匹配，四个已交付资产就在这一层，
  所以这是行为问题，不是命名问题。
* 格式版本门禁本身（`SUPPORTED_FORMAT_VERSIONS`，还有不受支持的文件产生的拒绝文
  本）：属于容器层，回退读取器保留自己的一份副本。Q5 说的是*兼容读取器*要走，没
  说*兼容诊断*也要走。
* `docs/CONTRACT.md` 的冻结文本，除非通过裁定编号（A0、6.11 第 2 项）。
* 本轮对 `tools/` 下的临时探针不作处理，一切保持原样。`tools/_v4survey.py` 与
  `tools/_order_scan.py` 有意读取已退役的布局，重命名它们会摧毁第 1 波证据；
  `tools/_nvdata.py` 与 `tools/_nvab.py` 调用过重命名前的行 API，会在重命名后的
  行键上出错（`audit R3`）。这四个里只有 `_order_scan.py` 仍在代码库中，已移植到
  格式 5 头部，且仍不在本文档范围内；其余三个已在 `c1a2a01` 中随格式 4 探针一并
  删除，没有文件可再重命名。探针名就是文件名，所以它们也不是命名残留。
* 任何会移动一个字节的东西：不动偏移、不动元素尺寸、不动 `DrawParams` 的 lane 索
  引、也不动头部字段顺序。1.5 W8 与 3.5 把变更限定在名称本身。

--------------------------------------------------------------------------------
## 8. 对 FORMAT.md 附录 B 的回答

`docs/FORMAT.md` 列出了六个指向本文档的对齐 TODO，并要求那些位置的内容不得抢先这
些裁定。下面按 FORMAT.md 的编号逐条作答。

1. **`cluster_space`、`cluster_summary`、`representation_dict` 及其 `cluster`
   键。** `cluster_space` -> `representation_space`，取值改为 `"local"`（Q1）。
   `cluster_summary` -> `representation_summary`（A30）。`representation_dict`
   保留原名：行内的 `cluster` 成员改称 `representation_index`，用作节键时改称
   `representations`（B16、B17/B18）。
2. **访问器一族。** `instance_of_cluster` -> `representation_owner_instance`，同
   时带上 Q4 的语义（3.3）；`part_of_mesh_cluster` ->
   `representation_owner_node`；`node_mesh_cluster` ->
   `node_mesh_representation`；`node_voxel_clusters` ->
   `node_voxel_representations`；`cluster_count` -> `representation_count`；
   `material_ids_of_cluster` -> `material_ids_of_representation`；
   `_check_cluster` -> `_check_representation`；`is_voxel_cluster` ->
   `representation_is_voxel`；`geometry(cluster)` 这个入口点改为接收
   `representation`。完整行见 2.A。
3. **汇总键与 `kind` 值。** `part` -> `local`、`mesh_cluster` ->
   `mesh_representation`、`voxel_clusters` -> `voxel_representations`、
   `cluster` -> `representation_index`；`owner_node`、`owner_instance`、`space`
   与 `kind` 这些名字里没有任何已退役词，也不受连带影响 -- 它们不变。`kind` 的*
   取值* `mesh` 与 `voxel` 逐字节不变（它们是 `KIND_MESH` / `KIND_VOXEL`，也是
   pick 记号），这正是 Q6 在同一句话里给出的裁定。
4. **`RepresentationId.rank` / `.level` 与标签文本。** 这里并没有可重命名的
   `rank` 成员：交付的 dataclass 在 `model.py:RepresentationId` `:176-180` 处写
   着 `(node, representation_index, kind, label, lod_error)`。`lod_index` 是一
   个*已发布的行键*（`facade.py:fill_lod_indices` 在 `:942` 写出，`lod_index_of`
   在 `:913` 读取），A42 已交付的那一半也随之落地。
5. **`CLUSTER_DTYPE`、`CLUSTER_FLAG_VOXEL`、`ARRAY_NAMES`、`KIND_*`、
   `parent_lod_error`。** 它们全部变更（Q2，"完整变更，在线名称也一样"）：
   `REPRESENTATION_DTYPE`、`representations`、`voxel_representation_indices`。这
   个标志常量不是改名，而是直接消失，因为现在的行有了 `type` 字段（A04）。
   `KIND_MESH` / `KIND_VOXEL` 不含已退役词，保持不变。`parent_lod_error` 本就用
   的是查看器的用词，也保持不变；构建方的 `parentMinError` 仍作为权威留在
   FORMAT.md 中（W8），这就是对最后那个从句的回答。
6. **存储记录约定。** FORMAT.md 把构建方的结构体名 `PackedRepresentation`、
   `PackedInstance` 留作构建方的用词，这是对的，保持不变；构建方的 "part" 并不是
   已交付实例记录携带的列，所以只是历史用词，不是标题用词。查看器一侧，表示所指
   向的那一行叫 **the representation row**（需要讲到包装细节时叫 **the packaged
   row**）；1.1 禁止 `part row`、`cluster row`，也禁止为这一行新造任何名词。所以
   附录 B6 恰好只有一段要改：那段说查看器里涉及存储行的句子要按构建方的记录来
   读，而那句话如今应作 `the representation row`。

--------------------------------------------------------------------------------

## 9. 第 3 轮执行记录

交付在 `dev/2-rename` 上完成。分支从 main 的 `94a32a1` 分出，没有推送到任何地
方，最后由 `33abbc1` 合入 main，所以下文写的是已合并的事实，不是交付声明。本节记
录第 5 节规划的那次运行：哪些改动落在哪个提交、交付与计划在哪些地方不同、门禁测
出了什么、哪些残留是有意为之。合并前取的数字仍保留标注；重新计数见 9.6 与 9.7。

### 9.1 落地的提交链

| 规则 6 | 哈希 | 主题 | 按提交自身的 diff 实测 |
| --- | --- | --- | --- |
| 1 | `320f8ca` / `94a32a1`，本就在 main 上 | `fix(load)`: the two reads of the retired field | 已没有可再删的东西；链条从提交 2 起步 |
| -- | `edd8c84` | `chore(tools)`: the executor, plus round 3 scope in the gate | 新文件，30 个 selfcheck 用例，未触及任何产品文件 |
| 2 + 3 | `a5f0951` | `refactor(core)`: the representation surface and the reader words | 六个文件共 449 处命中，397 处按表应用，29 处保留 |
| 2 | `4f04dce` | `refactor(fixtures)`: the writer vocabulary, `NAME_SPELLING` deleted | 260 处命中（169 + 91），239 处机械处理，20 处手工，2 处保留；全部 8 个产出资产（8 中 8）的 sha256 与 HEAD 相等 |
| 4 | `9de9729` | `refactor(cli)`: disclosure wording and the space-value copy | 8 处命中，5 处消失，3 处保留 |
| 5 | `70636a6` | `refactor(ui)`: outline vocabulary, `NODE_PART_KEY` deleted (seam E) | 254 处命中，214 处消失，40 处保留 |
| 6 | `cea2ec8` | `refactor(render)`: the debug layer (seam B), the packer keyword, shader prose | 350 处命中，333 处消失，17 处保留；32 条 `pack_draw_params` lane 未动 |
| 7 | `a27be5a` | `refactor(product)`: the last prose hits and the locals spelled `parts` | `atreeviewer/` 120 处命中 / 5 处需动作 -> 97 / 0 |
| 7 | `66e79e3` | `test(v4)`: assertions, test names, manifest keys | `tests/` 1308 / 1139 -> 127 / 0，16 个文件，新增 1214 行、删除 1239 行 |
| 7 | （本次提交） | `docs+tools`: prose, README transcripts, the scanner and the acceptance tool | `docs/` 1753 / 102 -> 0 处需动作，`tools/` 317 / 12 -> 0，README 30 / 7 -> 9 / 0 |

本文件每编辑一次，某个目录的总命中数就会漂移几个命中，因为扫描器扫到的行里就有提
到扫描器自己的那些行（W7）。需动作那一列不会漂移，验收看的正是这一列。

### 9.2 交付与计划的偏离及其原因

1. **规则 6 的第 1 个提交本就在 main 上。** 第 3 轮没有任何内容能称作 "先删除、
   后重命名"，所以第一个交付提交直接就是表层重命名。
2. **提交 2 与 3 合并进了 `a5f0951`。** `ARRAY_NAMES` 槽位 4、实例与节点的 dtype
   标签、`HierarchyIndex.__slots__` 字符串，是同一个重命名在三个文件里的三副面
   孔；若拆成两个提交，中间那个提交就构建不出投影，风险反而比合并更大。规则 6 点
   名的反模式 -- `container.py` 与 `_fallback.py` 分处不同提交 -- 并未发生：两个
   文件都在 `a5f0951` 里。
3. **fixture 落在 reader 之后**（`4f04dce` 排在 `a5f0951` 之后），与计划的顺序相
   反。后果很直白：在 `a5f0951` 的中间检出上，测试并没有全部通过。第 3 轮从没作
   过相反的论断；规则 6 自己的论点是提交 7 承载测量，所以更早的每个提交都拿自己
   内部跑得动的检查来验证（门禁、`compileall`、`check_ascii`、导入扫描，对
   `4f04dce` 还包括每个产出资产的 sha256 一致性）。全量套件的证据只存在于交付
   头。
4. **提交 7 变成了三个提交** -- 产品文案、测试，然后是文档与工具 -- 而不是规则 6
   允许的两个（7a、7b）。产品那一半最终装下了 `atreeviewer/` 的最后五处需动作命
   中；若把这五处折进一个 1139 处命中的测试提交，提交说明就讲不清那个提交改了什
   么。
5. **`delete-symbol` 位点改为重命名而非删除。** 门禁把六个分组局部变量登记为
   "derived instead"（`renderer.py` 1325/1340/1341、`status_text.py` 282、
   `check_py310.py` 96/99、`visual_acceptance.py` 659）。删掉这些变量，就得重写
   负责构造这个值的循环，那是行为变更，而第 3 轮的任务简报禁止这类改动。这六个变
   量现在叫 `key_items`、`fields`、`names` 和 `needle`。计划真正要求的删除则照删
   执行：`NODE_PART_KEY` 及其十行理由、`NAME_SPELLING` 开关、
   `_representation_kind` 里 `mesh`/`part` 的机会、`representation_space` 里
   `space`/`cluster_space` 的别名对。

### 9.3 行表是 `representation_rows`，不是 `representations`

A43 与 A14 都曾为存储行的 ndarray 规划 `.representations`。可这样一来，同一个属
性名就有三重含义：`representations(node)` 是逐节点的 id 列表，`AtreeResource` 本
来就有这个；`representations` 是槽位 4 的负载标签；而这个属性本身还会是一张表。
交付用的名称是

```
AtreeResource.representation_rows        resource.py:117  = views["representations"]
HierarchyIndex.representation_rows       model.py:386, in __slots__ at :368
AtreeResource.representations(node)      resource.py:313  the node form, unchanged
AtreeResource.representation(index)      the row form, unchanged
```

负载标签与属性刻意用不同的拼写指代不同的东西：`container.py` 里的那个元组，是文
件对这个数组的叫法；属性名则是读取器对自己建出的那张表的叫法。A43、A14 与第 3.1
节现在都这么写明。

### 9.4 两种语域实际如何落地

第 1.4 节规定：公开方法、参数、dtype 字段、JSON 键、CLI 记号与 WGSL 字段一律用规
范语域，函数局部变量与投影列才可以用简短语域。在 `93b3663` 上重读一遍，交付的正
是这样。

| 条目 | 提案 | 落地 | 理由 |
| --- | --- | --- | --- |
| A95 | `pack_draw_params(..., rep_index=-1)` | `representation_index: int = -1`、`geometry.py:878` | 公开关键字参数按 1.4 属规范语域；controller -> facade -> packer -> shader 整条链路共用一套词汇 |
| A113 | `common.wgsl` 中的 `rep_index: i32` | `representation_index: i32,  // lane 29`、`common.wgsl:84` | 结构体字段按 1.4 属规范语域；lane 编号与顺序未动 |
| A104 | `_representation_kind(row, rep_index)` | `_representation_kind(row, representation_index)`、`facade.py:_representation_kind`（`:3891`） | 同一规则；调用位点 `_chosen_entry` `:3479` 传入的是规范名 |
| A119 | `world_positions(rep_index)` | `world_positions(representation_index)`、`fixtures/synth_atree.py:world_positions` `:2312` | 方法参数按 1.4 属规范语域 |
| A105 / B28 | bundle 键 `rep_index`、`reps_own` | 如提案，`facade.py:HIERARCHY_BUNDLE_KEYS` `:1257-1282` | 这些是投影列，1.4 把它们归入简短语域；`rep_kind` 也正是在这一行里 |
| D15 | shader 注释与 `common.wgsl` 字段列表 | 如提案 | 改的只有注释文本；任何 lane、binding 或缓冲区尺寸都没有移动 |

`representation_rows`（9.3）是这一轮没有产出的名字：执行器把 `clusters` 映射为
`representations`（`_apply_naming.py:143`、`:155`、`:167`），`a5f0951` 里这一对
名称则是手工改出来的。审计 6 是另一处遗漏，而且那是 dev1 的代码：`finest_voxel`
与 `coarsest_voxel` 用了简短语域的 `rep_ids`（`model.py:finest_voxel:115`、
`model.py:coarsest_voxel:146`），1.4 在那里要求的却是规范语域；
`model.py:finest_voxel` `:138` 还引用了一个并不存在的 rep_ids。

### 9.5 运行期间扫描器与执行器的改动

下面每一条都是交付中新增或修正的分类规则，都配有一个锁定它的 `--selfcheck` 用例
（现为 42 个，第 2 轮结束时是 28 个）。

1. docstring 优先于代码形态模式：docstring 里的 ``
   `indexed by node or cluster id` `` 只是措辞，不是按名读取的成员。在 `edd8c84`
   修复；dtype 表是唯一例外。
2. `docs/review/**` 是另一位成员的 worktree，所以那里的命中一律记为
   `keep:review-record`，绝不改写（`93b3663` 处这类命中有 791 处，是所有类中最大
   的一类）。
3. 耦合组按 glob 匹配而不是按后缀，所以 `tests/fixtures/**` 与 `.wgsl` 文件都会
   出现在报告里，不会悄悄漏掉。
4. 由 `.split()` / `.strip()` / `join()` 绑定出的名字算 `keep:english`，不算符
   号：`for part in member.split(".")` 是惯用法（P4），selfcheck 用例
   `atreeviewer/_deps.py` 锁定了这条规则。
5. 已退役拼写出现在*键*字符串里时归 `rename-json-key` 或 `rename-archive-key`；
   出现在句子里就只是措辞。键分支需要一个形态守卫，因为 "the `clusters` array"
   是字节名，"there are no clusters" 是措辞。
6. 构建方名只要包在反引号里，出现在哪里都算 `keep:byte-authority`，注释
   （`atreeviewer/core/container.py` 用例）与 markdown 标题也不例外；而写到 *the
   builder calls it X* 的句子归 `keep:upstream-name` -- 唯一获准的 W5 提及
   （`model.py:SPACE_LOCAL` `:26`，由 `tools/_rename.py:2937-2939` 锁定）就收录
   在这个类里。
7. 行内的 `naming:keep`，或包住一块区域的 `naming:keep-begin` / `-end`，归
   `keep:annotated`：退役清单与决策日志必须写下这些已退役的拼写。G5 就是读取这些
   记录的门禁。
8. `tools/_apply_naming.py` 归 `keep:executor-map`：整个正文就是旧拼写映射到新拼
   写的列表，而执行器对每个位点都要先调用 `classify` 判定 -- 对同一个类，两边的
   判断永远不会分歧。
9. 形似路径的片段（`cache/probe_cluster.py`）是排查用的文件名，不是要重命名的名
   字；先用后赋值的位点只上报、不重命名，因为凭空造一个绑定，正是重命名在三层之
   外抛出 `AttributeError` 的原因。
10. G5 式的正文守卫："the part 10.55 withdraws" 是一条裁定引文；拒绝表的一行里出
    现两种拼写，这是有意为之，`tools/_rename.py:REFUSAL_TARGET`（`:306`）按名字
    豁免这些表 -- `atreeviewer/cli/protocol.py:RETIRED_WIRE_KEYS`（`:200`）就是
    其中之一。

### 9.6 门禁对交付的重新测量

```
G1 0 lines           (133 with only round 2's exclude, 76 with the executor out, 14 in scope)
G2 0 lines           (21 before the quotation filter, all 21 naming the stored column)
G3 6 lines           (50 including backticked quotations), 0 unquoted part identifiers
G4 exit 0, 0 actionable hits, in 60 files   (`93b3663`: 119; this delivery: 140, none in a doc)
G5 12 marked locations at `93b3663`: six regions (34 hits in CONTRACT, 29 in FORMAT, 65 here,
   35 in `docs/review/**`) and six inline marks (3 tests, 3 here); here 129 marks, 0 in review.
```

G4 的总命中数是本节唯一不稳定的数字：本节写成之前为 2039，2026-12-13 重跑为
2166，`93b3663` 处为 2489，`d34650c` 处在 65 个文件里共 2740，本 worktree 为
2734 -- 每删掉一条过时的标注，命中就少一处。140 处需动作项的分布是
`synth_assets.py` 135 处、`synth_atree.py` 3 处、`facade.py` 2 处，没有一个在文
档里。

另有两项检查，由交付方自报结果：

```
py -X utf8 tools/check_ascii.py        98 files clean at delivery, 105 at `93b3663`, 112 here
py -X utf8 tests/selftest.py --quick --refresh --budget 900     delivery: 1128 pass, 10 fail,
   4 error, 13 skip in 45.93s;  this tree: 1143 pass, 0 fail, 0 error, 13 skip in 42.13s of the
   900s budget, 1165 cases over the 1123 baseline, no coverage-0.00000 left.  Main: 1132 / 10 / 0 / 13.
```

覆盖率类的失败像第 4 节预测的那样消失了：`--refresh` 清单不再把一个已重命名的用
例同一个过时的模块名配对，于是带插桩的运行得以计入而不是跳过。
### 9.7 残留白名单

扫描器的命中按根目录统计；2026-12-13 在 `93b3663` 用 `tools/_rename.py` 自带的分
类器重新数过，临时文件不在扫描范围内。`docs` 列包含本文件的 518 处：

| 类 | README | product | tests | tools | docs | review | 理由 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `keep:upstream-name` | 2 | 51 | 32 | 0 | 140 | 0 | 格式契约引用的构建方结构体、列与记录名，外加 `model.py:26` 处的 W5 space 注释 |
| `keep:english` | 4 | 44 | 132 | 3 | 26 | 0 | P4：普通英语（"part of the picture"、"clustering at one edge"） |
| `keep:forensic-report` | 0 | 0 | 0 | 0 | 112 | 0 | `docs/v4_gaplist.md`（104）与 `docs/order_impact.md`（8），第 7 节 |
| `keep:byte-authority` | 0 | 16 | 10 | 0 | 24 | 0 | Q2：字节与偏移不变，描述它们的行保留存储层拼写 |
| `keep:annotated` | 0 | 0 | 3 | 0 | 63 | 35 | `naming:keep` 标记，G5：CONTRACT 里 34 处、FORMAT 里 29 处、本文件 65 处、`docs/review/**` 里 35 处，另有三个测试名 |
| `keep:naming-table` | 3 | 11 | 9 | 159 | 2 | 0 | 行的主语本身就是已退役的拼写；`cli/protocol.py` 与 `ui/facade.py` 中的 11 处出自拒绝表，ALLOWLIST 里没有一行能解释它们 |
| `keep:forensic-probe` | 0 | 0 | 0 | 76 | 1 | 0 | `tools/_` 系列勘查脚本，第 7 节 |
| `keep:executor-map` | 0 | 0 | 0 | 103 | 0 | 0 | `tools/_apply_naming.py`，正文就是旧拼写与新拼写的配对 |
| `keep:review-record` | 0 | 0 | 0 | 0 | 0 | 791 | `docs/review/**`，另一位成员的 worktree，只记录、绝不改写（`93b3663`） |
| **总计** | **9** | **159** | **268** | **341** | **368** | **826** | `93b3663` 处 64 个文件共 2489 处命中；119 处需动作，另有 46 处保留项对不上任何一行；需动作项没有一个在文档里 |

G3 留下的每一行文档，旁边都注明了允许它保留的规则。字节布局一改就会挪动
`docs/FORMAT.md` 里的那些行，所以这里按它们在文档中的位置、而不是行号来指认：

| 行 | 内容 | 允许依据 |
| --- | --- | --- |
| `docs/FORMAT.md` 第 4 节，表示标题 | 构建方的结构体名做标题主语，每个表示一行 | Q2、W2、标题中的结构体名 |
| `docs/FORMAT.md` 数组表，表示行 | 同一个结构体名，连同它存储的元素尺寸 | Q2，同上 |
| `docs/FORMAT.md` 元素尺寸行 | 表示数组所存储的元素 | Q2，数组存储的元素 |
| `docs/FORMAT.md`，引用的需求矩阵句子 | 落在已标记的附录 B 区域内 | G5 |
| （原 `README.md:5`） | 构建方归属从句 -- 已消失：当前代码库的 README 开篇只提到 representations | -- |
| （原 `docs/CONTRACT.md:89`） | 已退役的头部转储行 | 随第 2 节 2026-12-13 的重写一并消失 |
| `docs/CONTRACT.md`，已标记的裁定区域 | 把旧名字引用为旧名字 | 位于裁定区域内，G5 |

`93b3663` 处的 119 处需动作命中全是代码：`tests/fixtures/` 里 78 加 4 处、
`cli/protocol.py` 里 21 处、`ui/facade.py` 里 12 处、`ui/dock_manager.py` 里 4
处。文档里一处都没有。

### 9.8 交接

* **给 dev5 与 dev6 的应答字段现状。** `load` 应答 `format_version`、`nodes`、
  `representations`、`mesh_representations`、`voxel_representations`、
  `instances`、`leaf_nodes`、`materials`；`describe` 应答 `target`、
  `representation`、`published_representation`、`node_summary`、
  `representation_summary`；`pick` 应答 `representation_index`、`kind`、
  `label`、`lod_error`、`node`、`selected`、`space`。旧的 `clusters`、
  `cluster`、`cluster_summary`、`voxel_cluster` 与 `part` 键已消失：对合成资产里
  的 `AtreeResource` 与 `FallbackResource` 做属性清扫，两个对象上都找不到旧名
  字；`container.ARRAY_NAMES == _fallback.ARRAY_NAMES` 正是计划要求的交叉验证，
  也没留下任何别名（规则 7）。
* **如今需要的是断言真实数字，而不是断言名字。**
  `docs/review/w3_rename_audit.md` 6 取代了本次交付列出的八条，把跑得动的残留
  （1128 / 10 / 4 / 13）分成七类；唯一涉及数字的是 D 类那五处过时的锁定取值，七
  类里没有一类是文档。本 worktree 不含 `assets/`，所以 dev8 陈述的是自己能测的门
  禁残留（9.6、9.7），而不是套件运行。
* **`docs/CONTRACT.md` 第 2 节一度写明容器 2、一个已退役的格式版本、240 byte 头
  部与 56 byte 实例**，而同一张表的第 3、4 行仍带着已退役的数组名。这一点已在
  2026-12-13 对照当天的头部关闭：第 2 节把它们重新读了一遍，并列出它测量的四个文
  件。正式版的头部如今在十一数组表上读作容器 2 与格式版本 5、头部 168 byte，所以
  第 2 节同样应该重读一遍 -- 这个文件不在本次契约改动的范围内（A0）。
* **已记录的默认层级清单**仍以重命名前的函数名命名用例，所以只在默认层级运行的用
  例会继续列在旧名字之下，直到有人用 `--refresh` 重跑这一层级。
* 未做的事是遵照指令，不是疏漏：不推送、不合并、不在 main 上提交。
