# `.atree`（Assembly Tree）文件格式

本文档描述 `atreeviewer.core` 读取的字节。全文依据下列 builder 源码写成，也始终
与这些源码保持同步：

    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h
    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp
    ARP/Source/AssemblyTree/Builder/AssemblyTreeDefinitions.h
    ARP/Source/AssemblyTree/Builder/AssemblyTreeSettings.h
    ARP/Source/AssemblyTree/Builder/ATreeBuilder.h
    ARP/Source/AssemblyTree/Builder/ATreeBuilder.cpp
    ARP/Source/AssemblyTree/Builder/AssemblyTree.cpp
    ARP/Source/AssemblyTree/Builder/Representation.cpp
    ARP/Source/AssemblyTree/Builder/Encode/AssemblyTreeEncode.cpp
    ARP/Source/AssemblyTree/Utils/SGGX.h
    ARP/Source/Samples/AssemblyTreeBaker/UnitTest/UnitTests.cpp

下面列出的文件名都不带路径，均相对于 `ARP/Source/AssemblyTree/Builder`，单元测试
除外；行号对应 2026-12-20 当天 builder 的*worktree*状态。该代码库的状态就是提交
`a4afd6ed`（“ARP Update 2026.6.7”）加上五个 builder 文件里暂存的修改，
`AssemblyTreeResources.h` 也在其中。因此每处引用指明的是该打开哪个文件，而不是哪
个提交能逐字节复现这个文件。引用更早的修订版本时，把提交号写在文件名前面，形如
`c213d3b9:AssemblyTreeResources.h:54`。所有结构都是小端序，不含隐式填充。
builder 用 `static_assert` 锁定每个结构体的尺寸，`container.py` 用模块级断言锁定
同样的尺寸，所以悄无声息的布局改动会在导入时立刻报错。

整份文档有两条约定。

*版本。* 这里描述的字节属于容器版本 2（`AssemblyTreeResources.cpp:28`，在
`:311-317` 处校验），格式版本为 5（`AssemblyTreeDefinitions.h:78`，在
`AssemblyTreeResources.cpp:318-324` 处校验）。较早的格式没有读取器：查看器不带对
应的解码器，也没有兼容性开关，版本门禁碰到别的数字一律直接拒绝。第 7 节就是拒绝
清单。本文档说到字节布局时，引用的总是某一次 builder 修订，从不引用某个格式编
号。

*名称。* 节点的可绘制内容是一个**表示**：要么是网格表示，要么是基于体素 LOD（细
节层次）的表示。过去本文档不得不指出一道缺口，格式 5 把它补上了：存盘的行现在叫
`PackedRepresentation`，存盘的索引数组叫 `voxelRepresentationIndices`
（`AssemblyTreeResources.cpp:45-46`），文件和查看器用的是同一个名词。本文档说到
`part` 时只指 builder 的源网格概念，绝不指任何查看器对象。`docs/NAMING.md` 管的
是查看器侧的标识符、JSON 键名和已归档键名；本文档需要跟随它的地方，都汇总在附录
B。

## 1. 文件布局

    offset 0        header                168 bytes, never compressed
    offset 168      payload               payload_size bytes, lz4 frame or raw

载荷就是第 3 节的十一个数组按表格顺序拼接而成。没有索引，没有尾部记录，也没有任
何东西的第二份副本：头部给出元素计数，每个数组的起点就随之唯一确定，这正是
builder 自己的数组注释写明的（`AssemblyTreeResources.cpp:38-39`）。

`flags & 1` 决定压缩方式（`kFlagCompressed`，`AssemblyTreeResources.cpp:31`，在
`:217` 写入，在 `:341` 读回）。这一位置位时，载荷字节就是一个标准 LZ4 帧（magic
`04 22 4D 18`，四个随包发布的资产都已核对过），必须整体解码，因为压缩流无法
seek，而头部已经给出了大小（`:337-348`）。这一位没置位时，载荷不压缩，原样跟在头
部后面（`:292`，在 `:352` 读取）。其他标志位没有定义，四个随包发布的资产写入的都
是 1。

头部在任何内容进入压缩器之前就已写好，所以版本门禁从来不需要解压这一步：

    fs.write(reinterpret_cast<const char*>(&header), sizeof(header));   // :282

## 2. 头部（168 bytes）

`FileHeader` 声明在 `AssemblyTreeResources.cpp:74-105`，`:106` 处的
`static_assert(sizeof(FileHeader) == 168)` 把这个尺寸锁定了。

| 偏移 | 字节宽度 | 类型 | 字段 | 含义 |
| --- | --- | --- | --- | --- |
| 0 | 4 | char[4] | `magic` | `ATRE`（`:23`，在 `:310` 处校验） |
| 4 | 4 | u32 | `container_version` | 头部加数组的布局，当前为 2（`:28`，在 `:311-317` 处校验） |
| 8 | 4 | u32 | `format_version` | 解码后内容的布局，当前为 5（`AssemblyTreeDefinitions.h:78`，在 `:318-324` 处校验） |
| 12 | 4 | u32 | `flags` | bit 0：载荷是一个 LZ4 帧（`:31`，`:217`） |
| 16 | 8 | u64 | `payload_size` | 全部十一个数组未压缩时的字节数（`:82`，`:253-257`） |
| 24 | 8 | u64 | `voxel_materials_mask` | 材质 i 拥有体素时置位 bit i（`:83`，在 `Encode/AssemblyTreeEncode.cpp:743-744` 置位） |
| 32 | 4 | u32 | `num_rays` | builder 设置项（`:86`，`AssemblyTreeSettings.h:16`） |
| 36 | 4 | f32 | `ray_backup` | builder 设置项（`:87`） |
| 40 | 4 | u32 | `separable` | builder 设置项，布尔值（`:88`） |
| 44 | 4 | u32 | `voxel_ndf` | builder 设置项，布尔值（`:89`）；见第 5.1 节 |
| 48 | 4 | u32 | `voxel_opacity` | builder 设置项，布尔值（`:90`）；见第 5.2 节 |
| 52 | 4 | i32 | `normal_precision` | builder 设置项，有符号；默认值 `-1` 表示“未提出请求”（`:91`，`AssemblyTreeSettings.h:21`） |
| 56 | 4 | u32 | `normal_bits` | 八面体编码每轴的位数；本格式存储 8（`:94`，`AssemblyTreeDefinitions.h:25`） |
| 60 | 4 | u32 | `uv_bits` | UV 量化位数；本格式存储 16（`:95`，`AssemblyTreeDefinitions.h:33`） |
| 64 | 4 | u32 | `num_tex_coords` | 每顶点与每体素的 UV 组数，0..4（`:96`，`AssemblyTreeDefinitions.h:36`） |
| 68 | 4 | u32 | `has_tangents` | 属性记录中存在切线通道（`:97`） |
| 72 | 4 | u32 | `has_vertex_colors` | 导入的源数据带有逐顶点颜色；这**并不**决定颜色通道是否存在，颜色通道始终存在（第 5.0 节） |
| 76 | 12 | f32[3] | `mesh_bounds_min` | 装配空间 AABB（`:101`） |
| 88 | 12 | f32[3] | `mesh_bounds_max` | 装配空间 AABB（`:102`） |
| 100 | 16 | f32[4] | `mesh_sphere` | 围绕盒中心的球：中心 xyz，半径 w（`:103`） |
| 116 | 4 | u32 | `num_materials` | 本数据块中 NUL 结尾的名称个数（`:105`） |
| 120 | 44 | u32[11] | `counts` | 每个数组的元素个数，按表格顺序（`:104`，在 `:242-252` 写入） |
| 164 | 4 | -- | *(未使用)* | 168 字节结构体的对齐填充；builder 把头部整体零初始化（`:213`），没有任何写入器或读取器碰这四个字节 |

`payload_size` 必须等于 `sum(counts[i] * element_size[i])`。builder 就是按这个式
子算出它的（`:253-257`），再拿组装出的载荷跟这个数核对（`:272`）；读取器则在分配
内存之前重算一遍并断言（`:326-335`）。查看器也会校验这个数，而且是在碰到载荷之
前。四个随包发布的格式 5 资产上实测（键 `payload_size`）：A / B / C / D 分别为
71,976,932 / 71,139,228 / 9,720,896 / 8,179,312 字节，每一个都等于自己那张数组表
算出的总数。磁盘上的文件是 51,651,231 / 51,048,914 / 7,040,241 / 5,889,654 字
节，因为四个文件全都做了 LZ4 帧封装。


### 2.1 头部不携带什么

头部恰好就是上表那 24 个字段，别无其他。没有构建字符串，没有逐实例的 part 索引，
没有砖块预算，没有偏移表，也没有尾部记录。`counts` 是最后一个真实字段：它是
`u32[11]`，从 120 一直排到 164，而 164..168 这四个字节是**未使用**的 -- builder
把结构体零初始化（`AssemblyTreeResources.cpp:213`），此后不再写这四个字节，也没
有任何读取器去校验它们（`:241-252` 填充 counts，`:382-395` 仅凭 counts 读取载
荷）。写入器想在那里放什么都可以，读取器不得去看。

有两条推论，读取器都必须主动遵守，而不是指望自己撞见：

* **头部长度不是版本判别依据。** 上表里每个字段的偏移只属于这个结构体，换个布局
  写出的文件照样交出 168 个可读字节。跳过 `AssemblyTreeResources.cpp:318-324` 处
  的门禁也不会报错：`num_rays` 会把一段 ASCII 片段读成整数，`counts` 乘的元素大
  小来自一张已经对不上的表，载荷则会在任意位置切开。所以读取器必须把版本检查排在
  第二位：紧跟 magic，早于任何字段的解读。本仓库没有较早格式的读取器，也没有兼容
  性分支：门禁直接拒绝这些文件。
* **拒绝文案指明版本，绝不指明字节数。** 随包发布的门禁碰到版本不对的文件时，回
  答 “format version %d is not supported, this build reads format %s” -- 报的是
  文件携带的数字和本次构建所能读取的集合。两个读取器措辞完全相同，而且是刻意写得
  这么泛，因为过期的资产和损坏的头部换来的都是同一种拒绝。相比之下，“expected a
  168 byte header” 只是在论断某个工具输出了什么。错误字符串、测试 fixture 和测试
  本身都会写明拒绝的是哪个版本（第 7 节）。

### 2.2 查看器不得过度解读的头部字段

`num_rays` 只是请求时给出的设置，不是体素化器实际使用的数量：烘焙器先把这个请求
钳制到 `1..1024`，builder 再把它向上取整到 16 的倍数并钳制到 1024
（`ATreeBuilder.cpp:55`，`AssemblyTreeDefinitions.h:64`）。`normal_precision` 同
样只是一个请求：存盘的属性编码固定为 `NormalBits` 8，与它无关
（`AssemblyTreeSettings.h:24-27`，`Encode/AssemblyTreeEncode.cpp:118`）。读取器
解读属性记录时，键要取 `normal_bits`，绝不取 `normal_precision`。

`mesh_bounds_min`/`mesh_bounds_max` 就是根节点的盒子：builder 直接赋值
`resources.meshBounds = hierarchy.front().bounds`
（`Encode/AssemblyTreeEncode.cpp:604`），在四个随包发布的资产里，这两个字段都与
根记录逐比特一致。`mesh_sphere` *不是*根节点的 LOD 球。球心是盒中心，半径则由实
例的局部空间球与 BVH 节点自身的各级共同撑大（`:601-633`），所以在随包发布的资产
里，它比根节点自己的球还小（A：7.26809 对 9.79233，B：5.86166 对 6.62362，C：
2.98406 对 3.58062，D：1.86845 对 1.92724）。读取器需要一个包住整棵树的球时，取
根节点的 `lod_sphere`；头部的那个球只是 builder 自己的包围作业，回答的是另一个问
题。

四个随包发布的资产都带有：`container_version` 2，`format_version` 5，`flags` 1，
`num_rays` 64，`ray_backup` 0.0，`separable` 0，`voxel_ndf` 1，`voxel_opacity`
0，`normal_precision` -1，`normal_bits` 8，`uv_bits` 16，`num_tex_coords` 1，
`has_tangents` 0，`has_vertex_colors` 0，`num_materials` 2，
`voxel_materials_mask` 0x3，另有 108 字节的材质名
（`/Tree_Yoshino_Cherry_01_X/Materials/TwoSided_Material`、
`/Tree_Yoshino_Cherry_01_X/Materials/Tileable_Material`）。

## 3. 数组表

元素大小由格式定死，元素个数来自头部。下表的顺序就是写入顺序
（`AssemblyTreeResources.cpp:40-54`），这些大小就是 `kElementSizes`
（`:58-70`），载荷拼接也按同一顺序（`:261-271`）。

| # | 名称 | 元素大小 | 元素 |
| --- | --- | --- | --- |
| 0 | `material_names` | 1 | NUL 结尾的名称，数据块补齐到 4 字节（`:138-150`） |
| 1 | `instances` | 52 | `PackedInstance` |
| 2 | `nodes` | 76 | `PackedNode` |
| 3 | `voxel_representation_indices` | 4 | u32 表示索引 |
| 4 | `representations` | **56** | `PackedRepresentation`，即每个表示一行 |
| 5 | `material_ranges` | 12 | `PackedMaterialRange` |
| 6 | `decode_infos` | 64 | `PackedDecodeInfo` |
| 7 | `mesh_positions` | 12 | f32 x, y, z（`:66`，在 `:56` 锁定） |
| 8 | `mesh_indices` | 4 | u32 顶点索引，相对于这个表示 |
| 9 | `bricks` | 20 | `PackedBrick` |
| 10 | `attributes` | 1 | 字节，每个网格顶点与每个体素一条记录；见第 5 节 |

网格顶点与体素共用同一个 `attributes` 数组（`AssemblyTreeResources.h:79-80`）；
这两类数据没有第二条流可放，读取器要认识的步长也只有 `getAttributeStride()`
（`AssemblyTreeResources.h:221-224`）这一个。在四个随包发布的资产上实测，
`attributes` 按步长 12 恰好装下
`(sum of mesh row num_verts) + (sum of voxel row num_voxels)` 条记录：A 为
1,362,151 + 1,018,516 行，共 28,568,004 字节；B 为 1,362,151 + 980,686 行，共
28,114,044 字节；C 为 151,558 + 212,877 行，共 4,373,220 字节；D 为 151,558 +
124,979 行，共 3,318,444 字节。

每个数组都按固定顺序填充，因此同样的输入产生同样的字节
（`AssemblyTreeResources.h:161-169`）：节点按从根出发的 DFS 前序；表示行按 part
逐个写入，每个 part 先写自己的网格行，再写这个 part 的体素各级，**由精到粗**，最
后按节点顺序写 BVH 节点自身的各级；体素索引数组按节点顺序；材质范围、解码信息、
网格流、砖块与属性按表示顺序。在随包发布的资产上实测：每个节点的
`voxel_index_offset` 恰好等于前面各节点索引个数的累加值（四个文件全部如此，无一
例外），多级跨度内部的索引在每个跨度里都是升序（7292 / 4701 / 3426 / 779 个条
目），且没有任何行索引超过 `counts[representations]`。


### 3.1 盘上的名称，查看器的名称

格式 5 在 builder 一侧也把存储概念改了名：这一行叫 `PackedRepresentation`
（`AssemblyTreeResources.h:82-105`），节点的跨度所读取的索引流叫
`voxelRepresentationIndices`（`AssemblyTreeResources.cpp:45`、
`AssemblyTreeResources.h:62-63`），节点的网格指针叫 `meshRepresentationIndex`
（`:61`）。已退役的旧拼写在 builder 里还留着两处：一处在讲 Unreal 来源的注释文字
里 -- “The common representation header, FPackedCluster with 32-bit fields”
（`:68`）-- 另一处是烘焙器的 *part* 概念，那是源网格进入流程时的叫法。本文档称这
一行为 *representation*，*part* 只用来指那个源网格。

**改名字动不了任何字节。** 载荷完全靠位置定位：读取器按头部给出的顺序走完十一个
数组，用 `counts[i]` 乘以锁定的元素大小（`AssemblyTreeResources.cpp:38-39`、
`:58-70`，应用于 `:382-395`），所以查看器侧的标识符改不了文件里装了什么。
`docs/NAMING.md` 负责查看器的拼写；下表锁定的，正是读取器转译 dump 时真正需要的
残留对应。

| 它描述的字节 | builder 的名称（对字节具有权威性） | 查看器的名称 | NAMING.md 行 |
| --- | --- | --- | --- |
| 数组 4，每个表示一行 | `PackedRepresentation`、`representations` | `REPRESENTATION_DTYPE`、`representation_rows`、数组标签 `representations` | A01, A03 |
| 数组 3，节点跨度读取的索引流 | `voxelRepresentationIndices` | `voxel_representation_indices` | A02 |
| 节点的网格指针，节点偏移 64 | `meshRepresentationIndex` | `mesh_representation_index` | A06, A122 |
| 这一行的种类，行偏移 0 | `type`：0 网格，1 体素（`AssemblyTreeResources.h:84`） | `is_voxel`、`kind` | A04 |
| 唯一的属性流，数组 10 | `attributes`（`AssemblyTreeResources.cpp:52`） | `attributes` | A08 |
| 节点的跨度对，节点偏移 68 和 72 | `voxelIndexOffset`、`voxelIndexCount` | 保持不变 | -- |

种类这个字段值得专门强调：它是一个**值，不是一个位，也不是一个枚举**。`type` 在
网格行里存 0，在体素行里存 1（`AssemblyTreeResources.h:84`），写进去的就是这两个
字面量（`Encode/AssemblyTreeEncode.cpp:684` 和 `:716`）。builder 自己的
`RepresentationType` 用的是另一套编号 -- Unknown 0、Mesh 1、Voxel 2、Billboard 3
（`Representation.h:34-40`）-- 所以读取器若拿这个枚举硬套存盘的整数，就会把每个
网格行都读成体素行。第 8.1 节讲的是读取器这一侧。

本文档引用的每一个 builder 标识符 -- `PackedRepresentation`、`voxelLOD`、
`voxelIndexCount`、`AssemblyTreeResources.h:63` -- 都出自本仓库不会重命名的文
件。第 2、3、4、5 节描述字节，字段名就是盘上的名称；面向查看器的词汇从第 6 节开
始。


## 4. 结构体

### PackedInstance（52 bytes）

结构体声明在 `AssemblyTreeResources.h:32-36`，尺寸由 `:37` 处的
`static_assert(sizeof(PackedInstance) == 52)` 锁定。

| 偏移 | 类型 | 字段 | 含义 |
| --- | --- | --- | --- |
| 0 | f32[3][4] | `transform` | part 到装配空间那个矩阵的第 0..2 行 |
| 48 | f32 | `max_scale` | 这个变换里最大的轴向缩放 |

这个矩阵作用于**列向量**，因此平移在第 3 列：`p' = M @ p`，省略未存的最后一行是
`0 0 0 1`。`model.instance_matrix` 把这三行补全成一个 4x4 矩阵，
`model.matrix_for_row_vectors` 则产出行向量着色器想要的转置形式。

**这条记录不指明是哪一个 part。** `PackedInstance` 就是一个变换加一个缩放，别无
其他（`AssemblyTreeResources.h:34-35`）；编码步骤写进去的恰恰就是这两样
（`Encode/AssemblyTreeEncode.cpp:549-561`），所以文件里没有哪个字节说明某个实例
放置的是哪一个源网格。留下来的只有同一份源网格带来的分组，而分组可以恢复：放置同
一个源网格的叶节点，共享同一个 `mesh_representation_index` *以及*同一个体素跨
度。在四个随包发布的资产上实测：7 个不同的网格行承载 A 的 1181 个叶节点和 B 的
787 个，3 个网格行承载 C 的 618 个和 D 的 146 个；每一行的叶节点所指向的体素跨度
集合，也都恰好只有一个元素。这一点对归属查询有什么影响，由第 6 节和
`docs/NAMING.md` 说明。

`max_scale` 是 3x3 矩阵三个列缩放因子中最大的那个，也就是
`FMatrix44f::GetScaleVector().GetMax()`（`BuildMath.h:40-55`，在
`Encode/AssemblyTreeEncode.cpp:560` 调用）。用 builder 自己的 float32 算术，对全
部 1181 / 787 / 618 / 146 个实例实测：在每一个资产的每一个实例上，存盘数字都与最
大的**列**范数逐比特相等；与最大**行**范数相等的却只有 827 / 574 / 419 / 105 个
实例。所以要复现的是按列的那个公式。

`max_scale` 关系到 LOD 选择：一个局部空间表示换算到装配空间后，误差是
`representation.lod_error * instance.max_scale`（`AssemblyTreeResources.h:35`，
应用于 `Encode/AssemblyTreeEncode.cpp:362`）。在随包发布的数据上验证过：每个叶节
点的 `node.lod_error`，都等于自身体素跨度内最粗那级的误差乘以所属实例的
`max_scale`（1181 / 787 / 618 / 146 个节点，无一违反，float32 精确相等）。

### PackedNode（76 bytes）

定义见 `AssemblyTreeResources.h:50-64`，`:65` 的
`static_assert(sizeof(PackedNode) == 76)` 锁定尺寸。下面每个字段都对应 builder
自身结构体的一行，读取器推断这些含义的依据也正是这些行：

| 偏移 | 类型 | 字段 | 含义 |
| --- | --- | --- | --- |
| 0 | f32[3] | `bounds_min` | 子树包围盒，装配空间：各子节点包围盒的并集，**并且包含本节点携带的每一个表示**（`:52`） |
| 12 | f32[3] | `bounds_max` | 同一个并集（`:53`） |
| 24 | f32[4] | `lod_sphere` | LOD 球的中心在 xyz，半径在 w；并集规则相同，因此这个球包住子节点的球和本节点自己的各级（`:54`） |
| 40 | f32 | `lod_error` | 本节点**最粗**一级表示的误差（`:55`） |
| 44 | f32 | `parent_lod_error` | 父节点最精细那个表示的误差；根节点为 `1e10`（`:56`，`AssemblyTreeDefinitions.h:72`） |
| 48 | u32 | `mip_level` | 叶节点为 0，往上是 `1 + max(children)`（`:57`） |
| 52 | u32 | `child0` | 叶节点为 `0xFFFFFFFF`（`:58`） |
| 56 | u32 | `child1` | 叶节点或单子节点时为 `0xFFFFFFFF`（`:59`） |
| 60 | u32 | `instance_index` | 只有叶节点带，否则为 `0xFFFFFFFF`（`:60`） |
| 64 | u32 | `mesh_representation_index` | 只有叶节点带，否则为 `0xFFFFFFFF`（`:61`） |
| 68 | u32 | `voxel_index_offset` | `voxel_representation_indices` 中的首个条目（`:62`） |
| 72 | u32 | `voxel_index_count` | 条目个数，**按由精到粗排序：LOD0 最精细**（`:63`） |

节点 0 是根，数组按 DFS 前序排列，所以一棵子树占据连续区间
`[node, node + size)`，而且每个子节点的索引都大于父节点
（`AssemblyTreeResources.h:43-44`、`Encode/AssemblyTreeEncode.cpp:337-338`）。
`:392` 的注释“Preorder puts every child after its parent”说的就是这件事。四个资
产全部实测：没有任何子节点的索引小于父节点；全部 5482 行里， `mip_level == 0` 恰
好就是叶节点判据。

builder 用一句话说清了一行的两种角色 -- “A leaf names an instance, its part's
mesh representation and its part's voxel levels. An internal node names two
children and its own voxel level. A single instance has no internal nodes: its
leaf is the root.”（`a4afd6ed:AssemblyTreeResources.h:44-46`）-- 随包发布的数据
正是这句话描述的样子：A 有 2367 行 = 1181 个叶节点 + 1186 个内部行，B 1579 =
787 + 792，C 1240 = 618 + 622，D 296 = 146 + 150；每个叶节点都带一个
`instance_index` 和一个 `mesh_representation_index`，每个内部行两者都不带。内部
行里，A 有 6 行满足 `child1 == 0xFFFFFFFF`，B、C、D 分别为 6、5、5 行，这正是字
段注释里点明的单子节点情形。

有两条规则把两个误差字段绑在一起；builder 用两个不同的聚合量算出这两个值，所以读
取器必须把两个都存下来：

* 偏移 40 的 `lod_error` 是本节点最粗一级的误差：叶节点是
  `partNode.maxError * maxScale`，内部节点是 `treeNode.maxError`
  （`Encode/AssemblyTreeEncode.cpp:362`、`:380`，在 `:647` 拷贝进这一行）。
* 偏移 44 的 `parent_lod_error` 是**父节点最精细**一级的误差：builder 在
  `Encode/AssemblyTreeEncode.cpp:387-389` 把
  `childParentMinError = treeNode.minError` 传给两个子节点，根节点则得到
  `RootParentLODError` = 1e10（`:335`，`AssemblyTreeDefinitions.h:72`）。实测：
  四个资产的每一条父子链接（2366 / 1578 / 1239 / 295 条链接）上，子节点偏移 44
  的值都等于父节点自身体素跨度内最小的 `lod_error`，无一例外；根节点的偏移 44 就
  是 `1e10`。这份数据上两个字段因此相等 -- 每个随包发布的文件里，内部节点只带一
  级：`{1: 1186}`、`{1: 792}`、`{1: 622}`、`{1: 150}` -- 但这只是**对四个文件的
  观察结果，并非不变式**；`docs/CONTRACT.md` 10.89 裁定这两个字段是两回事。内部
  节点一旦重新带上一串 LOD 层级，再省掉偏移 44、改用父节点的偏移 40 取值，就成了
  潜在缺陷。

叶节点的跨度就是各 part 的 LOD 层级，而且这些跨度很长：A 的 1181 个叶节点持有
`{5: 572, 6: 264, 4: 251, 7: 94}` 个条目，B 持有
`{5: 414, 4: 200, 6: 172, 7: 1}`，C 持有 `{4: 286, 5: 332}`，D 持有
`{4: 101, 5: 45}`。在一个跨度内部，`lod_error` 沿存储顺序严格递增，四个资产的
16198 个条目全都如此 -- 没有并列，任何地方都不下降 -- 这正是第 8.1 节和
`docs/CONTRACT.md` 10.82 对照这一代文件所设的门禁。并列本身仍然合法：这里的严格
递增来自 builder 的 `numVoxels` 链，而不是一条格式规则。

不论盒子还是球，存的都符合注释声明的并集，builder 从不在加载时拿点云重新拟合：叶
节点取 `instance.transformedBoundingBox` 和 `instance.transformedBoundingSphere`
（`Encode/AssemblyTreeEncode.cpp:360-361`），内部节点取 `treeNode.boundingBox`
和 `treeNode.boundingSphere`（`:378-379`）； `AssemblyTreeResources.h:46-48` 另
外写明了这条并集声明，所以查看器只需读这两个字段，不必重算 -- 见第 8.5 节。

### PackedRepresentation（56 bytes）-- 每个表示占一行

定义见 `AssemblyTreeResources.h:82-104`，`:105` 的
`static_assert(sizeof(PackedRepresentation) == 56)` 锁定尺寸。一行要么是网格行，
要么是体素行，正如注释写的“the other payload is zero”（`:68-69`）：种类直接写在
偏移 0（`:84`）。

| 偏移 | 类型 | 字段 | 含义 |
| --- | --- | --- | --- |
| 0 | u32 | `type` | 0 = 网格，1 = 体素；写入这两个字面量的位置是 `Encode/AssemblyTreeEncode.cpp:684`、`:716` |
| 4 | f32 | `lod_error` | 体素行存的是它自身的体素尺寸（`:85`，`Representation.cpp:154`），**网格行为 0**（`Encode/AssemblyTreeEncode.cpp:685`）；同一个 part 各级的值都在 part 空间，运行时按实例的 `max_scale` 缩放（`AssemblyTreeResources.h:76-77`、`:85`） |
| 8 | u32 | `decode_info_index` | 指向 `decode_infos` 的索引（`:86`） |
| 12 | u32 | `first_material_range` | 指向 `material_ranges` 的索引（`:87`） |
| 16 | u32 | `num_material_ranges` | 这些范围的条数（`:88`） |
| 20 | u32 | `num_verts` | 网格字段段：本行的顶点数（`:91`） |
| 24 | u32 | `position_offset` | 网格字段段：指向 `mesh_positions` 的索引（`:92`） |
| 28 | u32 | `num_tris` | 网格字段段（`:93`） |
| 32 | u32 | `index_offset` | 网格字段段：指向 `mesh_indices` 的索引（`:94`） |
| 36 | u32 | `num_voxels` | 体素字段段（`:97`） |
| 40 | u32 | `brick_offset` | 体素字段段：指向 `bricks` 的索引（`:98`） |
| 44 | u32 | `num_bricks` | 体素字段段（`:99`） |
| 48 | u32 | `attribute_offset` | **两种类型通用**：`attributes` 内的字节偏移（`:102`） |
| 52 | u32 | `attribute_stride` | **两种类型通用**：每个顶点或每个体素占的字节数（`:103`） |

上面的偏移就是结构体按声明顺序的排布。格式 5 重排了这条记录，把共用的那一对属性
字段挪到最后，所以这张表和 builder 的排布一致：网格字段段 20..32，体素字段段
36..44，共用字段段 48..52（`:90-103`）。`attribute_offset` 总共只有一个，不是每
种类型各一个（`:79-80`）。

对四个随包发布资产的实测结果如下，这也是读取器唯一需要的判别依据：

* `type` 只有 0 和 1，再无别的值（A 的 1231 行里有 7 个网格行 + 1224 个体素行，B
  的 837 行里 7 + 830，C 的 639 行里 3 + 636，D 的 167 行里 3 + 164）。
* 每一行里，另一类的字段段全是零：网格行的 `num_voxels`、`brick_offset`、
  `num_bricks` 全是 0；体素行的 `num_verts`、`position_offset`、`num_tris`、
  `index_offset` 也全是 0（3074 行里 0 处违反）。
* 每一行的 `attribute_stride` 都是 12，也就是 `has_tangents` 为 0 时
  `getAttributeStride()` = `NormalBytes + ColorBytes + numTexCoords * UVBytes`
  算出的值（`AssemblyTreeResources.h:221-224`）。
* `attribute_offset` 按行序非递减，相邻两条非空行之间则严格递增；什么都不装的
  行，会把这条流当前的末端原样重复一遍。
* 四个文件的每一行上，`decode_info_index` 都等于本行的索引，且
  `counts[decode_infos] == counts[representations]`（`:247`、
  `Encode/AssemblyTreeEncode.cpp:675`）。读取器仍然必须**跟着这个字段走**，不能
  想当然地认为它就是行号：这层间接是格式声明的一部分
  （`AssemblyTreeResources.h:86`），合成文件完全可以把索引写成乱序。

网格行把 `mesh_positions` 和 `mesh_indices` 铺满：每行的网格字段段是一段连续片
段，所有片段合起来的并集就是整个数组，因此网格行的 `sum(num_verts)` 等于
`counts[mesh_positions]`，`sum(num_tris) * 3` 等于 `counts[mesh_indices]`
（`Encode/AssemblyTreeEncode.cpp:687-694`）。实测：四个文件各有 1362151 /
1362151 / 151558 / 151558 个顶点和 5749113 个索引，无间隙也无重叠。一个元素就是
一个顶点，即一个 12 字节的 `f32x3`，这里用不到除以三；`position_offset` 是顶点索
引，不是字节偏移。

体素行同样把 `bricks` 铺满：体素行的 `sum(num_bricks)` 等于 `counts[bricks]`
（180974 / 169142 / 37004 / 21401），`sum(num_voxels)` 则给出属性流中的体素行数
-- 1018516 / 980686 / 212877 / 124979。

### PackedMaterialRange（12 bytes）

定义见 `AssemblyTreeResources.h:108-113`，`:114` 锁定尺寸。`first_element`
（u32）以这个表示的第一个三角形为基准；体素表示则以第一个砖块为基准（`:110`）。
`num_elements`（u32）。`material_index`（u32）是材质表的索引（`:112`）。一个表示
内的各段范围首尾相接，恰好把每个元素覆盖一次：builder 从 `firstElement = 0` 开始
逐段遍历（`Encode/AssemblyTreeEncode.cpp:215`，网格范围见 `:158-168`，体素范围见
`:173-265`），并按表示逐个追加（`Encode/AssemblyTreeEncode.cpp:678-680`）。四个
随包发布的资产实测：2407 / 1650 / 1260 / 324 段范围把每行的三角形数或砖块数铺
满，无间隙也无重叠；`sum(num_material_ranges)` 等于 `counts[material_ranges]`，
出现的材质索引只有 0 和 1 两个值，与 `num_materials` 2、`voxel_materials_mask`
0x3 相符。

### PackedDecodeInfo（64 bytes）

定义见 `AssemblyTreeResources.h:118-122`，尺寸由 `:123` 锁定。先是 `uv_scale`
f32[4][2]，再是 `uv_bias` f32[4][2]，每个 UV 组都有一对分量；序号不小于
`num_tex_coords` 的组全为零（`:116-117`，
`Encode/AssemblyTreeEncode.cpp:269-297`）。反量化按 `uv = bias + q * scale` 计
算，`q` 就是存储的 16 位值（`AssemblyTreeResources.h:116`、
`Encode/AssemblyTreeEncode.cpp:96-102`，其中 scale 在 `:292` 按
`range / 65535.0f` 算出）。在随包发布的文件上实测，`num_tex_coords` 都是 1：没有
任何一条解码信息在第一组之外还有非零值；使用分量最多的一行也只用到 16 个浮点数中
的 4 个；A 的 1231 行里有 6 行全零（B、C、D 各有 2 行）-- 这些行对应的表示没有需
要解码的 UV 范围。

没有任何分量被取负，原点也没有被挪动：存储的 `v` 沿用导出该资产的那个工具的原
点，所以 `v = 0` 是图像的*下*缘，`v = 1` 是上缘。这就是 GL 约定，USD 导入路径保
留的也是这条约定 -- 参考样例把 `UsdPreviewSurface` 的 y 翻转烘焙进导入的 UV，才
能得到同样的效果。解码器的任何环节都不该去“纠正”这条约定：查看器对齐参考样例的办
法是在送往 GPU 的途中把解码出的纹理行翻一次面，位置在
`render/materials_gpu.load_image_rgba`（契约 10.50）；因此 `uv0` 通道可以继续报
存储的数字，同一张贴图照样能正确落到网格和体素两条路径上。在这里再翻一次 `v`，每
张贴图就等于翻了两次。

### PackedBrick（20 bytes）

定义见 `AssemblyTreeResources.h:135-140`，尺寸由 `:141` 的
`static_assert(sizeof(PackedBrick) == 20)` 锁定。

| 偏移 | 类型 | 字段 |
| --- | --- | --- |
| 0 | u32[2] | `voxel_mask` |
| 8 | u32[2] | `position_and_max` |
| 16 | u32 | `vertex_offset` |

一块砖就是所属表示的体素网格中的一个 4x4x4 方块。砖内体素 `(x, y, z)` 的占用位是
`x | y << 2 | z << 4`（`AssemblyTreeResources.h:146`，由
`Representation.cpp:605-616` 处 `i % 4`、`i / 4 % 4`、`i / 16` 的取位方式得
出）；存掩码时把位序反转，方便 builder 统计前导零
（`AssemblyTreeResources.h:128-129`、 `Encode/AssemblyTreeEncode.cpp:446-447`，
`AssemblyTreeResources.cpp:175` 再还原）：

    mask64 = (reverse_bits_32(voxel_mask[0]) << 32) | reverse_bits_32(voxel_mask[1])

`position_and_max[0]` 按从低到高的位序打包：bits 0..1 存 `block_max.x - 1`，bits
2..3 存 `block_max.y - 1`，bits 4..5 存 `block_max.z - 1`；bits 6..24 是 19 位
有符号原点 `x`，bits 25..31 是 `y` 的低 7 位。`position_and_max[1]` 的 bits
0..11 存 `y` 的 bits 7..18，bits 12..30 存 `z`
（`AssemblyTreeResources.cpp:177-188`，写入在
`Encode/AssemblyTreeEncode.cpp:470-471`，读回在
`AssemblyTreeResources.cpp:179-190`）。每个分量都按 19 位做符号扩展
（`AssemblyTreeDefinitions.h:18`），覆盖 `-262144..262143`。位置装不下时，
builder 宁可拒绝，也不截断（`Encode/AssemblyTreeEncode.cpp:452-460`）；一个体素
都不装的砖，builder 同样拒绝（`:428`）。

`vertex_offset` 是这块砖第一个体素的索引，**基准是 `attributes` 中这个表示的第一
个体素**，不是全局行号（`AssemblyTreeResources.h:131-133`；编码步骤在
`Encode/AssemblyTreeEncode.cpp:723`、`:260` 重建出表示内的局部值，再交给
`packBrick`，`Encode/AssemblyTreeEncode.h:42` 写明了这一点）。于是这块砖第 `k`
个体素所在的行 -- `k` 按从低到高的顺序给解包后掩码里的置位计数 -- 是

    row = rep.attribute_offset / rep.attribute_stride + brick.vertex_offset + k

同一个表示的各体素，按砖块的存储顺序逐砖排开。在四个随包发布的资产上实测：1224 /
830 / 636 / 164 个体素行里，每行第一块砖的 `vertex_offset` 都是 0，之后每块砖的
`vertex_offset` 恰好等于前面各砖掩码 popcount 之和（180974 / 169142 / 37004 /
21401 块砖，无一例外）；上面公式指向的行都落在这个表示所占的行区间内，而各掩码
popcount 之和等于 `num_voxels`。没有一块砖是空的，也没有一块砖装满：A 的 180974
块砖里没有一块达到 64，B、C、D 同理。

在这个表示所处的空间里，一个体素的中心是

    (brick_origin + brick_offset + (0.5, 0.5, 0.5)) * lod_error

（`AssemblyTreeResources.h:75-77`）。`decode.brick_fields` 和
`decode.unpack_brick` 用一轮向量化处理完成以上全部步骤。
## 5. 属性流

只有一条属性流。`attributes` 是最后一个载荷数组，元素大小为 1
（`AssemblyTreeResources.cpp:52`、`:69`）。所以一个表示的 `attribute_offset`，就
是这条流内的字节偏移；`attribute_stride` 则是单条记录的宽度。不管是网格行还是体
素行，这两个字段含义相同，因为“网格顶点与体素共用一条属性流和一种布局”
（`AssemblyTreeResources.h:79-80`、`:102-103`）。两类行都由同样的四次调用写入，
先后次序也一致（`Encode/AssemblyTreeEncode.cpp:698-712` 对应网格行，`:727-741`
对应体素行）；记录内容同样不取决于它属于哪类行：

    record i of representation R = attributes[attribute_offset + i * attribute_stride]
        i in [0, num_verts)    for a mesh row
        i in [0, num_voxels)   for a voxel row

布局如下，按写入方追加的顺序列出（`Encode/AssemblyTreeEncode.cpp:114-154`）：

    normal   u8[4]  octahedral x, y at normal_bits, then two padding bytes
                    (appendNormal, :114-123)
    tangent  u8[4]  only when has_tangents: octahedral x, y of the tangent direction，
                    0x00 when tangent.w is negative else 0xFF, one padding byte
                    (appendTangent, :125-136; guarded at the call sites :702, :731)
    color    u8[4]  always present: RGBA8 (appendColor, :138-144)
    uv0..n   u16[2] per set, little-endian (:104-108), num_tex_coords sets
                    (appendUVs, :146-154)

另有一条步长公式，取自文件自身的标志位，而不是取自某一行
（`AssemblyTreeResources.h:221-224`，常量见 `AssemblyTreeDefinitions.h:41`、
`:44`、`:49`、`:52`）：

    stride = NormalBytes + (has_tangents ? TangentBytes : 0) + ColorBytes + num_tex_coords * UVBytes

步长是整个文件的属性，不是某个表示的属性。头部说明可选通道存不存在；有的部件带可
选通道、有的不带时该怎么办，构建方也作了交代：“部件一旦带有这些可选属性，整条流
就都存储它们；输入里没有的属性改存默认切线或白色”
（`AssemblyTreeResources.h:182-184`；默认值在
`Encode/AssemblyTreeEncode.cpp:110-112`，在 `:704`、`:733` 处取用）。所以每一行
都重复同一个 `attribute_stride`；拿任意一行的 `attribute_offset` 除以步长，得到
的商就是这一行在流中的首条记录索引。

**颜色通道在本格式中不是可选的。** `has_vertex_colors` 记录导入的源有没有逐顶点
颜色（`Encode/AssemblyTreeEncode.cpp:546` 从树上读出它；头部字段见
`AssemblyTreeResources.cpp:96`，`:231` 处写入，`:372` 处读回）。这个标志只改变写
入方放进这四个字节的*值*，不改变这四个字节存不存在：`appendColor` 对每一类行的每
一条记录都会运行（`:708-709`、`:737-738`），没有颜色的表示存的是 `kWhite`
（`:112`）。读取方若按这个标志推算记录大小，就会拿错误的步长去读随包发布的文件；
若把它当成通道开关，又会跳过一个确实存在的字段。

四个随包发布的资产实测下来，报出的值全是 `normal_bits` 8、`uv_bits` 16、
`num_tex_coords` 1、`has_tangents` 0、`has_vertex_colors` 0（section 2.2）。每个
文件的每一行，步长都是 4 + 4 + 4 = 12；四条流的长度分别是 28,568,004 /
28,114,044 / 4,373,220 / 3,318,444 字节。因此 A/B/C/D 各装得下 2,380,667 /
2,342,837 / 364,435 / 276,537 条记录 -- 这个数目恰好就是 section 3 为这个数组定
下的不变量：网格行的顶点数加体素行的体素数。下面的核查扫过整条流的每一条记录，不
做抽样：

* 四个文件的每一条记录，第 2、3 字节都是零，这正是 `appendNormal` 写下的填充
  （`Encode/AssemblyTreeEncode.cpp:121-122`），没有别的来源；
* `r`、`g`、`b` 在每一条记录里都是 255，网格记录与体素记录皆然 -- 源没有顶点颜
  色，这些字节显示的就是默认的白色；
* `a` 在每一条网格记录里都是 255（1,362,151 / 1,362,151 / 151,558 / 151,558），
  在体素记录里则从 1 分布到 255，均值 110.6 / 110.3 / 107.3 / 101.3。这个字节就
  是 NDF 各向异性，section 5.1 至 section 5.3 说的正是它；
* UV 那一对用满了 16 位 -- 两个分量都能取到 65535 -- 两个分量同时为零的体素记录
  只有 18 / 3 / 5 / 3 条，网格记录里一条都没有；
* A 的两条网格记录和 B 对应的两条记录带着八面体对 `(0, 0)`，这正是构建方为零长度
  法线写下的值（`Encode/AssemblyTreeEncode.cpp:482-489`）；四个文件的任何体素记
  录都不是这样，C 和 D 更是一条都没有。

八面体解码与 `octahedronDecode` 互为镜像（`AssemblyTreeResources.cpp:194-207`、
`AssemblyTreeDefinitions.h:25`）：

    fx = x * (2 / (2^bits - 1)) - 1
    fy = y * (2 / (2^bits - 1)) - 1
    fz = 1 - |fx| - |fy|
    t  = clamp(-fz, 0, 1)
    fx += (fx >= 0 ? -t : t)
    fy += (fy >= 0 ? -t : t)
    n  = normalize(fx, fy, fz)

`(0, 0)` 解码为 -Z，网格中心解码为 +Z。对一条轴对齐的法线来说，
`octahedronEncodePrecise`（`Encode/AssemblyTreeEncode.cpp:478-530`）给出的正是这
个结果；编码器又会在精确点周围的四个格子中挑更准的那个（`:496-530`），所以读取方
把一条法线往返解码，不应指望拿回自己就近取整的那个结果。

颜色除以 255 归一化，语义同 `FLinearColor::QuantizeRound`：NaN 和负值归到 0
（`Encode/AssemblyTreeEncode.cpp:88-93`）；构建时无论 `normal_precision` 的要求
是什么，颜色都按每通道 8 位存储（`AssemblyTreeDefinitions.h:27-30`）。UV 按分量
用 `uv = bias + q * scale` 解码（`AssemblyTreeResources.h:116-117`）：scale 取这
个表示实测的 UV 范围除以 65535 的商，范围为零就存零
（`Encode/AssemblyTreeEncode.cpp:291-292`）；超出源 UV 组数的各组保持为零
（`:273`、`:150`）。

### 5.0 体素颜色通道各自承载什么

构建方的两条评论在同一字节上互相矛盾。`AssemblyTreeResources.h:215-218` 把这条记
录描述成“RGBA8 颜色（A 是 NDF 各向异性，B 是开启不透明度时的覆盖度；输入没有颜色
时为白色）”；`AssemblyTreeDefinitions.h:27-29` 却说 alpha 通道“承载 NDF 各向异性
（开启不透明度体素时承载覆盖度）”。一个把覆盖度放在 `b`，另一个放在 `a`。

源代码实际的行为比这两种说法都窄。构建方把插值后的网格颜色写进颜色通道，没有颜色
就写白色；这段代码从不按体素另设分支
（`Encode/AssemblyTreeEncode.cpp:737-738`）。体素循环的 NDF 分支随后**只**覆写
`color.a`（`Representation.cpp:490-498`）。射线测出的覆盖度
（`Representation.cpp:364`）只在 `voxel_opacity` 关闭时用来稀疏化体素集合
（`:385-412`），编码步骤里从不写进任何顶点属性。因此已签入的代码里没有任何路径会
把覆盖度写进 `color.b`。

四个随包发布的资产的 `voxel_opacity` 都是 0，每个文件的每条体素记录都把
`color.b` 写成 255 -- 这些体素数都是从每个文件的整条流里读出来的：1,018,516 /
980,686 / 212,877 / 124,979。源网格没有顶点颜色时，白色默认值就是这样留下的；本
查看器测过的数据也只有这一种状态。

读取方要遵守的要求，按稳妥程度排列：

* 只要 `voxel_ndf` 为 1，`color.a` 就保留文档写明的含义，section 5.1 至 section
  5.3 都以这一点为前提。四个随包发布的资产的 `voxel_ndf` 都是 1。
* `voxel_opacity` 为 0 时 -- 随包发布的每个资产都如此 -- `color.b` 就只是个普通
  颜色通道，而这些资产从不填充这个通道。
* `voxel_opacity` 为 1 时，头部注释*声称* `color.b` 承载覆盖度，但当前的构建方并
  不产生这个值，读取方还不能据此建立规则。Appendix C 就此询问负责人：查看器应当
  (a) 仅在 `voxel_opacity` 为 1 时把 `b` 读作覆盖度，还是 (b) 在上游写入方出现之
  前忽略 `b`。查看器的 `A_DATA_COVERAGE` 命名（section 5.2）已经偏向 (a)，可依据
  的只是一个在随包发布的资产里从未真正承载过数据的字节。这是把该问题留作未决的第
  二条理由。

### 5.1 体素法线是一条轴而不是一个方向

每个随包发布的资产里 `voxel_ndf` 都是 1，这时构建方会用体素法线分布函数的主轴，
覆写每个体素插值得到的网格法线：取单元体内那些法线的面积加权二阶矩张量，归约掉最
各向同性的那一对特征值，存下来的就是剩下的这条轴。见
`Representation.cpp:490-498` （体素写入循环的 `voxelNDF` 分支）和
`Utils/SGGX.h:128-164`（`fitIsotropic`）： `fitIsotropic` 把最接近相等的两个尺度
取平均放进 `alpha.x`，剩下的放进 `alpha.y`，再取 `alpha.y` 的特征向量作为中心。
轴没有约定的符号，这直接影响读取方能从字节里得出什么结论。

**符号不承载任何信息**。`center` 是一个特征向量（`SGGX.h:160`），符号本就无从确
定，所以存下的方向是朝向表面还是背离表面，取决于求解器，而不是几何本身。读取方若
把符号当作表面朝向，对照同一个按网格绘制的叶节点来看，完全可能把任意比例的体素叶
节点放进相反的半球。无论材质的双面标志怎么写，查看器都在 `shade_fragment()` 里把
体素法线转向眼睛，并把这一决定放进 `DrawParams` 的 `axis_normal` 槽位
（`render/geometry.py:pack_draw_params`）。

**这个字节说明这条轴是法线，还是法线所在的平面**。每个尺度是单元体内法线沿对应方
向的均方根：尺度大，说明法线沿这个方向变化多；尺度可忽略，说明几乎不变。
`fitIsotropic` 把三个尺度中最接近相等的两个取平均放进 `alpha.x`，剩下的留作
`alpha.y`，再取 `alpha.y` 的特征向量作为轴；构建方在 `alpha.x` 超过 `alpha.y` 时
写下 `1 - 0.5 * alpha.y / alpha.x`，没超过时写下 `0.5 * alpha.x / alpha.y`
（`Representation.cpp:497`、`SGGX.h:162-163`）。

* 字节低于 0.5：剩下的尺度压过一对可忽略的尺度。这个单元体里有一小块法线单一的贴
  片，轴就是那条法线，缺的只是符号 -- 至于符号值多少，上面那段已经说得很清楚。
* 字节高于 0.5：一对张得很开的尺度，加上为零的剩余项。这些法线都在穿过这条轴的平
  面内，所以这条轴是一根管子的轴 -- 一根细枝、一片叶缘 -- 它是用来给*内部*着色的
  方向，而不是着色的依据。
* 三个尺度相等时答案恰好是 0.5，但随包发布的文件上这个取值说明不了任何问题，因为
  数据里根本没有它：0.5 经 `quantizeUNormTo8` 量化得 128
  （`Encode/AssemblyTreeEncode.cpp:89-93`），而 A/B/C/D 的 2,380,667 / 2,342,837
  / 364,435 / 276,537 条记录里，没有一条的这个字节等于 128。退化的单元体走的是
  另一条路，落进第二种读法：循环比较的那个比值是 `0 / 0`，不是有效数值，因此永远
  追不上一路记下的最大值（`SGGX.h:147-153`），交回的轴只是求解器对退化特征值返回
  的任一特征向量。

记录里没有别的东西能恢复出平面内部的一个方向，本查看器也不去平面之外找：
`render/shaders/common.wgsl` 里的 `ndf_visible_normal()` 取眼睛看到的那半个椭球
的均值，结果只取决于轴和这个字节。均值解释不了的部分，是分布在单个单元体内的自身
散布；体素视图在法线通道上相对网格视图保留的残差，测的是这种散布，不是这条规则。
`docs/CONTRACT.md` 10.57 至 10.59 记录了这次替换掉的锥形与转换，10.66 记录现在
成立的读法；检验这些裁定所用的一致性测量，基准是已退役的资产生成结果，所以这条规
则在这四个文件上成立到什么程度，仍是 Appendix C 的一项未决事项。

### 5.2 同一个字节在两条流里各有各的含义

网格颜色是 RGBA8，alpha 通道是不透明度，所以 `alpha_clip` 会让网格淡出。体素颜色
把同一个字节复用为 NDF 各向异性。这两种用法不只是互不相干，方向恰好相反：体素尺
度的低端是*可信*的情形，网格尺度的低端正是不透明度裁剪要丢掉的那一端。

随包发布资产里的两条流直接把这种倒置摆了出来。四个文件的每条网格记录里网格 alpha
都是 255，所以按今天的数据，无论材质编辑器把裁剪设成什么，网格都裁不掉。体素
alpha 反而散布在整个范围上：按字节算中位数是 70 / 63 / 85 / 61，低于 section 5.1
那个 0.5 切换点的记录占 0.584 / 0.584 / 0.619 / 0.631，落在 84 及以下的记录占
0.535 / 0.545 / 0.498 / 0.587 -- 材质编辑器的 `DEFAULT_ALPHA_CLIP` 停在 0.333
（`core/materials.py`），84 正是这时裁剪要丢掉的字节值。所以把体素字节当不透明度
处理的读取方，会把每片叶子大约一半的体素丢掉 -- 四个文件里有三个超过一半 -- 而且
最先丢掉法线正确的体素。

`world_normal` 和 `base_color` 是材质通道，`vertex_normal` 却不是 -- 两条法线通
道能在同一个资产上彼此不一致，原因就在这里。因此查看器用
`DrawParams.color_a_data` 说明这次绘制的通道是两者中的哪一个 -- 头部 `voxel_ndf`
为 0 时是 `A_DATA_COVERAGE`，为 1 时是 `A_DATA_ANISOTROPY`，网格则是
`A_DATA_OPACITY`（`render/geometry.py:64`、`pack_draw_params`） -- 并保持体素的
顶点 alpha 为 1.0；材质编辑器的不透明度照样生效，因为规则指着的正是这个通道。见
`docs/CONTRACT.md` 10.56 与 10.63。

section 5.0 说那份清单里的覆盖度命名并不完整，原因正在这里：`voxel_ndf` 为 0
时，头部注释*还*声称占据 `color.b`，而上面的裁定说的是 `color.a`。无论
`voxel_ndf` 取什么值，它都不是版本开关，所以那条裁定在它测量的那个字节上照原文成
立。

### 5.3 各向异性字节决定体素携带哪一条法线

section 5.2 拒绝当不透明度用的那个字节，还回答了第二个问题：记录里的这条轴究竟是
不是法线。按 section 5.1 读这个字节：字节偏低的记录带一条能用但符号未知的表面法
线；字节偏高的记录带一条位于表面平面内的轴，却没有法线。格式里没有任何东西为第二
种情形记下第二条法线。这种情形下，拿存储的轴跟任一单一参考方向打分，都不是有明确
定义的操作：一片薄叶把两组相反的网格法线合为一体，构建方起步时取面积加权均值，两
组法线在其中相互抵消，剩下的就是残差 -- 残差的长度恰好在字节偏高的地方偏低。

残差不是噪声，而是网格本身，叶节点就指向它：这个节点的体素采样自哪个网格表示，写
在节点记录偏移 64 处（`AssemblyTreeResources.h:61`），所以同时持有体素与网格的读
取方，尽可去问三角形表面朝向哪一边。这第二个来源可达，读取方用得上；本查看器却不
再用它。从网格读出一个方向再写进体素绘制，体素通道与网格之间的一致性就只是复述网
格自己的结果；而且凡是没有加载那个表示的帧 -- 远处的叶节点、资产并不随包发布的网
格、内存预算受限的会话 -- 画出来的就不再是这棵树的体素视图。`docs/CONTRACT.md`
10.66 记录了那次转换的撤回 -- 那次转换用的正是这个来源 --
`render/voxel.surface_planes` 随之消失；10.62 测量了叶片的两面和那些让最近三角形
的选择变成掷硬币的平局，10.61 测量了更早那条信任通道检验的边界，10.59 测量了与之
一同检验的转换，10.58 是此前的平面规则，10.57 是更早的盒面规则。那些测量的对象是
已退役的资产生成结果，section 7 说那些结果没有读取方；它们依赖的格式事实 -- 节点
的网格指针、唯一那条无符号的轴、这个字节的两种读法 -- 就是上文重述的这几条。

当前文件确实新增了一样东西：这个字节在一个部件各层级上的形状，按整条流测量。按
section 3 陈述的顺序 -- 从细到粗 -- 取一个部件的体素行：资产 A 的第一个部件依次
有 221,829 / 82,327 / 28,706 / 9,251 / 2,710 / 718 / 157 个体素，字节均值为
110.3 / 116.4 / 121.3 / 125.7 / 121.5 / 123.0 / 124.3，最小值为 1 / 2 / 3 / 9 /
19 / 49 / 72。有两件事值得读取方注意。下限随层级上升：单元体越粗糙，对表面采样越
稀疏，能装下单一法线贴片的就越少，A 的第一个部件最粗的那几行一条饱和记录都没有
（最大值为 254 / 253 / 227，对比更细四行的 255）。而这个分割从不塌缩：即便在最粗
的那一行，仍有 0.573 的体素位于切换点之下，所以对字节某一端做特判的规则必须在每
一个层级上运行。

## 6. 空间：表示处于什么空间里

这条规则渲染器绝不能弄错，构建方也早已把它写在适用行上方的注释里
（`AssemblyTreeResources.h:71-80`）：

* 一个**网格表示**是一个完整的部件，位置以 float32 存储，处于部件空间
  （`AssemblyTreeResources.h:71-73`）。绘制时套用这个叶节点的实例变换。
* 一个**由叶节点引用的体素表示**是同一个部件的某个 LOD 层级 -- “部件的体素层级处
  于部件空间中”（`:76-77`） -- 所以它和同一叶节点的网格行同处一个空间，接受同一
  个实例变换。
* 一个**由内部节点引用的体素表示**是构建方在装配空间里合并进来的 BVH 代理（“BVH
  的代理处于装配空间”，`:77`）。它的变换是单位变换；再套一次实例矩阵就构成二次变
  换。

随包发布的数据直接显出了这种划分：体素行一分为二。资产 A 的 2367 个节点中，有
1181 个叶节点和 1186 个内部节点。叶节点引用的 38 个不同体素行落在 7 个区间里，内
部节点合起来恰好引用 1186 个不同的行。没有任何一行同时出现在两侧，38 + 1186 正好
是文件里的全部体素行。B 是 830 行里的 38 + 792，C 是 636 行里的 14 + 622，D 是
164 行里的 14 + 150。A 的六个代理完全不携带体素（`num_voxels` 0；B、C、D 各两
个） -- 那是没有自身层级的节点，这样的行应当跳过，而不是当作疑点。

叶节点那一侧是共享的，代理那一侧不是；空间问题之所以能从字节上回答，靠的正是这种
共享。A 的 1181 个叶节点按（网格行，体素区间）恰好分成 7 组，规模为 260 / 251 /
249 / 167 / 97 / 94 / 63。组内每个叶节点都指名一个不同的实例、一个不同的 12 浮点
矩阵 -- 最大的一组里，260 个不同变换围着同一条网格行和同一批体素行，而整个实例数
组一共有 1181 个不同的矩阵。B、C 和 D 只是规模不同，同样重复这一模式（组大小为
209 / 204 / 200 / 114 / 58 / 1 / 1、286 / 264 / 68、101 / 27 / 18）。同一行若由
若干个位置不同的叶节点绘制，就不可能是装配空间。

`AtreeResource.representation_space(representation_index)` 返回 `"local"` 或
`"assembly"`，`AtreeResource.transformed_positions(node, representation_index)`
替调用方套用这条规则。这条规则不依赖这几个字面词：节点包围盒、LOD 球，还有头部里
的 `mesh_bounds_*`，全都属于装配空间。

`docs/CONTRACT.md` 10.86 冻结了这两个字符串取值：局部空间返回 `"local"`，装配空
间保持 `"assembly"`，取值认不出来就明确报错，而不是悄悄退回单位变换。**已落地**
-- `atreeviewer/core` 定义了 `SPACE_LOCAL = "local"`，`pack_draw_params` 默认为
`space: str = DRAW_SPACE_LOCAL`，这个槽位由 `draw_space_lane` 打包；碰到别的记号
就交给 `normalize_draw_space`，由它抛出 `GeometryUploadError`。
`DRAW_SPACE_LANES` 之外的记号没有任何别名，调用方要是仍传这种记号，就会当场失
败。WGSL 那一侧的槽位保持 0/1 含义：字面词在查看器一侧，字节不在。

摆放同一个源部件的叶节点都共用同一条网格行，所以会有若干叶节点引用同一行；
`representation_owner_instance` 报出编号最小的归属叶节点，纯粹是为了让答案在多次
加载之间保持稳定。格式里并不存在部件索引，也没有任何东西藏在这一切背后可供返回：
`PackedNode`（`AssemblyTreeResources.h:50-64`）和 `PackedInstance`（`:32-36`）
都不带它。部件索引过去所编码的身份，如今就是一个叶节点所指那些行的分组；要如实查
明归属，只能遍历节点。`docs/NAMING.md` 固定了沿用下来的名字；不论签名最终如何，
读取方能提供的派生事实就是这些，而且全都能在随包发布的资产上测出来：

* 某一行归属的叶节点集合，按顺序给出，来自节点记录（`voxel_index_offset` 各区间
  的并集，加上叶节点的 `mesh_representation_index` 取值）；
* 任取一个叶节点，报出它的实例、它的网格行、排好序的体素范围 -- 这个三元组就是部
  件索引的替身；
* 共用同一条网格行和同一个体素范围的叶节点分组，也就是上面那 7 / 7 / 3 / 3 组 --
  已退役的 `part_of_mesh_cluster` 报告的正是这个。

**唯一堵死的那条路。** 归属只从节点表读，别处一概不读（`docs/CONTRACT.md`
10.85）。一个区间的长度、它在 `voxel_representation_indices` 里的位置、那些行的
先后顺序，都不是归属的证据。在今天的数据上它们看着像证据，其实不是：每个叶节点区
间都是一段连续递增的行索引序列（A 的全部 7 个元组、C 的全部 3 个元组，无一例
外），而构建方的填充规则只承诺“体素表示索引按节点顺序”
（`AssemblyTreeResources.h:165`）。因此按连续性分组的读取方在四个随包发布的资产
上都能答对，可一旦某个构建方换一种方式排布区间，这种正确就再也保不住了 -- “没有
行同时出现在两侧”是 section 3 所列那些排布带来的结果，不是其中任何一项承诺。所以
将来的文件完全可以把同一行同时交给相邻的一个叶节点和一个内部节点，而任何游程长度
都看不出这一点。

同一条规则也能从实例这头读回来：A 的 1181 个实例中，每个都恰好由一个叶节点指名，
既没有未被引用的，也没有被引用两次的（B 为 787，C 为 618，D 为 146）。不同网格行
的数量等于源网格数量 -- A 与 B 是 7，C 与 D 是 3 -- 所以“这个实例摆放哪个网格”答
得出，但只能借助叶节点回答。仅凭实例记录，文件里没有任何东西能回答这个问题。
## 7. 版本与拒绝规则

`container_version` 管头部和数组表，`format_version` 管解码后的内容，两者独立变
化。读取方只接受容器版本 2（`AssemblyTreeResources.cpp:28`）和格式版本 5
（`AssemblyTreeDefinitions.h:78`），遇到其他版本号一律抛出 `AtreeFormatError`，
消息里写明读到的是几、要的又是几 -- 因为换成任何别的做法，拿到的都是看似合理的错
误数据。这里没有别的分支可走：更早的版本在本查看器里既没有解码器，也没有挑选解码
器的开关，所以请求其他格式版本的文件，与请求查看器从未写出过的容器的文件，读取方
在同一处一并拒绝。

这些门禁的先后顺序很重要，因为自构建方开始写容器 2 起，所有头部的前 32 字节布局
都相同（section 2.1）。别的格式版本既能过魔数测试，也能过容器测试，唯一拦得住它
们的是偏移 8 处的 `format_version`；读取方必须停在这一关，不能再往下走 -- 往下读
进入的就是一个在偏移 32 处含义已经不同的头部。构建方自己的 `deserialize` 走同样
的顺序：魔数（`AssemblyTreeResources.cpp:310`）、容器（`:311-317`）、格式
（`:318-324`）、数组表逐段求和后同 `payload_size` 核对（`:326-335`），查看器与之
镜像对应（`container.py:ContainerHeader.validate`）。

版本判断绝不能牵扯头部长度，两个方向都不行。168 是这个头部的大小
（`AssemblyTreeResources.cpp:106`），不是版本标记：读取方只消耗 `HEADER_SIZE` 字
节，用偏移表断言这个大小，既不拿长度推版本，也不拿版本推长度；版本消息里也从不承
诺某个字节数（`container.py`、`ContainerHeader.HEADER_SIZE` 以及那些偏移断言）。
一道拿长度当依据的门禁，就算碰巧和正确的读取方结论一致，一致的理由也是错的，头部
布局一旦改动，它给出的结论就会偏离正确的读取方。

命中下面这些条件的文件同样直接拒绝，不许猜。构建方只检查第一组，对其余几项不做说
明 -- `deserialize` 把 `normal_bits`、`uv_bits`、`num_tex_coords`、
`has_tangents` 和 `has_vertex_colors` 直接拷进资源，不做检查
（`AssemblyTreeResources.cpp:368-372`） -- 所以下面凡是没有引用构建方代码行的地
方，门禁就归读取方，出自读取方的裁定，而不是从构建方继承：

* 磁盘上不足 168 字节（`AssemblyTreeResources.cpp:308`），
* 魔数不是 `ATRE`（`:310`），
* `num_tex_coords` 落在 0..4 之外 -- 写入方会把请求钳制到 `MaxUVs` 4
  （`ATreeBuilder.cpp:32`），`PackedDecodeInfo` 也只有四个槽位
  （`AssemblyTreeResources.h:120-121`），
* `num_materials` 大于材质名称块的字节数（`ContainerHeader.validate`），
* 载荷短于 `payload_size`（构建方在 `AssemblyTreeResources.cpp:355` 拒绝，读取方
  在 `decompress_payload` 里拒绝），
* 读完十一个数组之后载荷仍有剩余字节。构建方自己那一版也会拒绝同一情形
  （`AssemblyTreeResources.cpp:396`，
  `"Assembly Tree file '{}' has trailing payload data."`），而
  `docs/CONTRACT.md` 10.88 要求读取方同样处理。这一条已经落地：载荷短于承诺的长
  度就拒绝，过长的也拒绝，并且在任一读取方切片之前就把多出的字节数报出来
  （`container.py:decompress_payload`、`_fallback.py:_parse_payload`）。有一处不
  对称必须讲明，不能假定它不存在：`read_container` 把整个文件读进内存，
  `decompress_payload` 度量尾部，所以明文载荷的尾部拒得了，压缩载荷的尾部拒不
  了，因为头部携带的信息只有 `payload_size`（`AssemblyTreeResources.cpp:80`），
  解码器又会把丢掉的东西藏起来 -- 在本解释器上实测，
  `lz4.frame.decompress(frame + b"JUNKBYTES")` 不报任何错就返回正确的 11 字节，
  一帧后面再接一整帧也一样。因此压缩文件的尾部是*未经检查的*，对此作别的说法，等
  于承诺了容器给不了的保证，
* `flags` 里除 bit 0 之外的任何位。`AssemblyTreeResources.cpp:31` 只定义了一位
  `kFlagCompressed = 1`，写入方只设这一位（`:217`），读取方在 `:341` 按它分支，
  所以带第二位的文件，构建方根本做不出来。这条由 10.88 裁定，在
  `ContainerHeader.validate` 里对照 `FLAG_KNOWN_BITS` 强制实施，
  `_fallback.py:_parse_header` 有镜像。随附资产两种情形都碰不到：四个文件的
  `flags` 都是 1，所以这条规则要的是测试 fixture，不是资产，
* 一条解码失败的 LZ4 流，
* `payload_size` 与数组表不一致（`ContainerHeader.validate`；构建方在
  `AssemblyTreeResources.cpp:326-335`），
* 砖块掩码的 popcount 与所属表示的 `num_voxels` 不一致，
* 砖块数组违反 section 4 的前缀规则：首个 `vertex_offset` 不是 0、某个偏移没有按
  前一块砖掩码的 popcount 前进、或最后一块砖的偏移加上自己的 popcount 后超出
  `num_voxels`。在随附资产上整体测量 -- 1,224 / 830 / 636 / 164 条体素行和
  180,974 / 169,142 / 37,004 / 21,401 块砖 -- 这条规则无一例外，原因正是构建方自
  己的填充循环（`Encode/AssemblyTreeEncode.cpp:722-723`），
* 砖块顶点偏移非单调或越界，以及掩码为空的砖块 -- 构建方拒绝后者
  （`Encode/AssemblyTreeEncode.cpp:428`，“一块砖没有体素。”），
* 砖块原点超出 19 位有符号字段段的取值范围，构建方在写入时就拒绝
  （`Encode/AssemblyTreeEncode.cpp:453-461`），读取方也绝不能悄悄做符号扩展，
* 材质区间没有铺满所属表示的元素；区间数量和砖块数量对不上的体素表示
  （`Encode/AssemblyTreeEncode.cpp:175`）；材质索引大于等于 `MaxMaterials` 64
  （`AssemblyTreeDefinitions.h:57`，检查点在
  `Encode/AssemblyTreeEncode.cpp:188`），
* 节点的体素区间里 `lod_error` 在任何位置**下降**。要求拒绝这条的是
  `docs/CONTRACT.md` 10.82，那条消息要把节点 id、出现下降的那一项的字节偏移和这
  两个值装进一行 ASCII。**并列不是违规**，而且这四个文件上根本没有这个问题：四个
  索引数组的全部 16,198 个条目都严格递增（section 4）。文件仍然可以让两个层级并
  列，一道要求严格增长的门禁就会拒绝这样的文件，这就是 10.82 说的是 decrease 的
  原因。两个读取方用完全相同的方式执行这条；镜像既不许更松，也不许更严，
* 下面这些**不拒绝**，列在这里是为了没人再把它们加回去：`voxel_materials_mask`
  里大于等于 `num_materials` 的位不算错误（10.88）。掩码标出哪些材质拥有体素，稀
  疏的掩码对读取方毫无成本。注释称它是“体素表示所使用的材质，
  `FResources::VoxelMaterialsMask`.”（`AssemblyTreeResources.h:196-197`），唯一
  的写入方只是对本表示的体素实际引用的那些区间做一次无条件 OR
  （`Encode/AssemblyTreeEncode.cpp:744`），所以集合里留个空洞既能表示出来，也毫
  不奇怪。随附资产是稠密的情形 -- 四个文件的 `num_materials` 都是 2，掩码都是
  `0x3` -- 所以稀疏情形只是没检验过，不是不存在；一个见到稀疏掩码就拒绝的读取
  方，等于替构建方加上了一条它从未说过的稠密度要求，
* `normal_bits` 不是属性记录存的那个 8，因为更宽的八面体编码会从两字节字段段里读
  出来，再被当作一个看似合理的方向返回，
* `uv_bits` 不是属性记录存的那个 16，同样的理由，方向相反，
* `lod_error` 不是正数的体素表示，因为这个字段就是体素棱长：盒体范围、表示包围盒
  和 LOD 排名都按它缩放，所以零或负值不是一个精细的层级，而是根本没有任何尺寸，
* 某个节点的体素范围越出体素索引数组之外；或者索引数组已经空了，却仍有节点声称拥
  有其中的区间。两种情况都上报而不裁剪，因为裁剪过的区间会把节点的表示列表打印出
  来，好像资产只持有幸存的那几个层级，
* 没有任何节点引用的表示，因为这样就没有任何变换规则可用 -- 构建方直接拒绝这一情
  形（`Encode/AssemblyTreeEncode.cpp:583`，“装配树含有没有任何节点拥有的表
  示。”），同一份表示编码两次也在拒绝之列（`:572`）。

尺寸不一致的消息要写明单位 -- 比较的两侧都是字节数，不带单位的整数读起来像元素计
数：

    payload_size %d bytes does not match the array table, which needs %d bytes
    payload holds %d bytes, header promises %d bytes
    array %s needs %d bytes at offset %d, the payload holds %d bytes

这几条消息逐字取自 `container.py:validate`、`decompress_payload` 和
`array_views`，第一条在 `_fallback.py:_parse_header` 有镜像。这几条都不引用头部
偏移，出现的只有读取方自己加上的文件名。

CLI 要把错误写进单行的 JSON 外层结构（envelope），所以
`errors.single_line_ascii` 规定每条消息都必须压成一行可打印 ASCII。

上面这份列表是故意实施两遍的。`cli/_fallback.py` 负责读头部与载荷，只在核心导入
不可用时供 `--fallback-reader` 会话使用；它把上面这些条件连同写明数值的常量一起
重述 -- `normal_bits` 8、`uv_bits` 16、`num_tex_coords` 0..4、正的 `lod_error`、
严格递增的 `vertex_offset` 且没有零体素的砖块 -- 而不是先接受一个字段再把掩码缩
小。镜像拒绝的条件如果比它所镜像的读取方少，就会对本产品认定已经损坏的文件给出答
复，所以两者要在同一批测试 fixture 上相互校验。头部 168 字节、section 3 的元素大
小这些常量，两侧都自带，所以两侧都属于这个版本：用其他布局建出来的测试 fixture，
检验的是一道已经不存在的门禁，这些 fixture 归 dev8 重建。

## 8. 读取方保证什么

本节的规则不存放在文件里；它们由读取方派生，UI 和 CLI 应当直接采用，而不是重新派
生一遍。

### 8.1 表示顺序

`AtreeResource.representations(node)` 返回 `RepresentationId` 记录，顺序就是容器
存下的顺序，而这个顺序本身有含义：

* 体素层级排在列表最前，也就是按存储顺序**从细到粗：条目 0 是 LOD0，最精细的层级
  ** （依据是 `AssemblyTreeResources.h:63` 的“按从细到粗排序：LOD0 是最精细
  的”、构建方自己的节点字段 `Encode/AssemblyTreeEncode.cpp:305`、`:565` 处的写入
  顺序）。读取范围端点时，读到的就是这条规则命名的那个端点；不索要端点、直接按下
  标索引这个列表的读取方，就是 10.81 禁止的那个缺陷。
* `lod_error` 沿存储顺序**非递减，而不是严格递增**。四个随附文件里恰好严格递增：
  四个索引数组共 16,198 个条目，0 次并列和 0 次下降（section 4）。格式里没有任何
  东西承诺这一点，所以读取方打印的排名来自存储位置，而不是来自一次排序；下面的并
  列规则就是为了让两者保持一致。
* 叶节点若拥有网格，就把网格追加在全部体素层级之后。网格根本不在节点的体素区间里
  -- 指出它的是 `PackedNode` 偏移 64（`AssemblyTreeResources.h:61`，在
  `Encode/AssemblyTreeEncode.cpp:653` 填充），区间只由节点的体素层级填充
  （`:655-658`）-- 所以“追加”说的是读取方那份列表，不是字节的存放方式。网格是精
  确的，因此它是所有表示里最精细的（`AssemblyTreeResources.h:72-73`、
  `Encode:685`）；按存储顺序它反而排在最粗的体素层级*之后*，而不是最精细的那个之
  后，所以这条规则必须表述为“网格最后”，不能从误差推导。实测：四个资产的每一个叶
  节点都拥有一个网格行（四个资产各有 1181 / 787 / 618 / 146 个叶节点，指向 7 / 7
  / 3 / 3 个不同的行，section 6），所以下文那个无网格叶节点的情形只是防御性的，
  并没有检验过。
* 体素的 `lod_error` 就是那一行自身的值；网格行的则是 `0.0`。

查看器一侧的这部分**已经落地**：`HierarchyIndex.representations` 返回存储顺序并
禁止排序；`AtreeResource.default_representation` 则按取值给出自己的答案 -- 叶节
点有网格就取那个网格，否则经由 `finest_voxel` / `coarsest_voxel` 取到那个
`lod_error` 端点 -- 所以节点列表的两端都不必按下标索引。**一条规则同时管住并列的
两端：存储位置最靠前的那一档胜出**（`model.py:finest_voxel`、
`_voxel_end_by_error`），这正是 10.80 冻结的那条规则。提出要求的是
`docs/CONTRACT.md` 10.79/10.80/10.81，规则落在哪里由 `docs/ARCHITECTURE.md` 2 说
明。

`AtreeResource.default_representation(node)` 对“这个节点首先显示什么”给出唯一答
案。按 `docs/CONTRACT.md` 10.79/10.80，它讲的是取值而不是槽位：**拥有网格的叶节
点返回那个网格，否则返回 `lod_error` 最小的层级 -- 取值并列时取 LOD 索引最小的那
一档 -- 只有节点根本没有任何几何时才返回 `None`**。读取方通往 LOD 层级两端的唯一
入口，是 `atreeviewer/core/model.py` 里的 `finest_voxel` 和 `coarsest_voxel`；任
何改成按下标索引这个列表的调用点，都是 10.81 禁止的那个缺陷。

随附数据只多说明了一件事：两种读法在这一点上一致。每个内部节点恰好携带一个体素层
级（A 里 1,186 个中有 1,186 个，B 里 792 个中有 792 个，C 里 622 个中有 622 个，
D 里 150 个中有 150 个 -- section 4 的内部区间直方图里，每个都是单个 `{1: n}`
条目），所以“最粗的代理”和“唯一的代理”选出同一行，没有网格的叶节点显示 LOD0。A
的六个代理和 B、C、D 各两个代理选出的都是 `num_voxels` 为 0 的行，那是一个结果为
空的层级，不是一处失效的引用。这个数目是**关于这四个资产的观察，不是格式的不变量
**：`voxel_index_count` 是计数而不是标志（`AssemblyTreeResources.h:62-63`），
`:161-169` 处的排序规则也不限定一个节点能携带多少层级。`docs/CONTRACT.md` 10.89
值得记住的是那一句：代码不得对根节点特判，不得假定内部节点只有一个层级，也不得靠
寻找计数大于 1 的区间来算“最粗的可用 LOD”。

UI 在选取列表里显示的标签，就是这些记录的 `label` 字段
`"node %d voxel LOD %d (%.4f)"`，其中的数字是从精细端数起的排名：LOD0 就是误差最
小的层级。凡是打印这个排名、或按这个排名算出位置的地方，都由契约 10.80 锁定。

### 8.2 JSON 安全的摘要

`AtreeResource.node_summary(node)` 和
`AtreeResource.representation_summary(rep)` 返回纯文本、JSON 安全、纯 ASCII 的字
典，键名本身就是稳定的契约。`representation_summary` 既接受 `RepresentationId`，
也接受直接给出的行索引。`representation_dict(rep)` 是单个表示共用的序列化形式，
`node_summary["default_representation"]` 装的就是它，所以两者不会漂移。

在读取方与 UI/CLI 之间的这份契约里，键的集合没有变化；格式决定的是其中哪几个键当
前这个文件还答得上来，而这些名字随着重命名一起换了位置。`node_summary` 的键：
`node`、`leaf`、`child0`、`child1`、`instance`、`mesh_representation`、
`voxel_representations`、`voxel_levels`、`mip_level`、`lod_error`、
`parent_lod_error`、`bounds`、`lod_sphere`、`representations`、
`representation_labels`、`default_representation`、`space`。`representations` 是
一个计数；可点选的标签在另一个独立列表里。索引缺失时取值是 `None`，绝不会是哨兵
数字。`representation_summary` 的键：`representation_index`、`node`、`label`、
`kind`、`space`、`lod_error`、`vertices`、`triangles`、`indices`、`voxels`、
`bricks`、`elements`、`attribute_stride`、`owner_node`、`owner_instance`、
`materials`、`material_runs`、`material_names`、`has_tangents`、
`has_vertex_colors`、`has_colors`、`num_tex_coords`、`uv_scale`、`uv_bias`。
（`elements` 和 `material_runs` 在本文档更早的一版里缺失；读取方是在提交
`c0e5159` 中拿到这两项的，该提交把它们和表示拥有的 `material_ranges` 行交叉校验
-- 见 `AtreeResource.representation_summary` 和
`tests/test_material_columns.py`。）

这份列表要对照格式逐条来读：

* `part` 给不出取值。实例记录（`AssemblyTreeResources.h:32-36`）和节点记录
  （`:50-64`）都不存部件索引，所以这个键过去承载的取值不在文件里。它随那个术语一
  起退役，而不是被重新派生出来；替代它的是什么，`docs/NAMING.md` 有说明，取而代
  之的派生事实列在 section 6。
* `parent_lod_error` 携带父节点的*最细*误差（section 4，PackedNode 偏移 44），存
  储的字段本身就说明了这一点 -- “父节点各表示中最小的误差；根节点处为
  RootParentLODError”（`AssemblyTreeResources.h:56`）。求最小值计入的集合包含父
  节点的网格行，并按从细到粗的顺序存储，所以任何把这个键说成“父节点最粗的阈值”的
  文字，错的都在取值本身，不只是措辞。
* `voxel_levels` 是表示的计数，顺序如 section 8.1 所述：从细到粗。
* `has_tangents` 和 `num_tex_coords` 的答案由头部给出，解码后的 `Geometry` 遵从
  头部，因为同一条步长公式要用到这两者（section 5）。`has_vertex_colors` 只是来
  源信息：它说明导入的源有没有带颜色，并不充当某个字段段的开关
  （`AssemblyTreeResources.h:182-184`、`Encode/AssemblyTreeEncode.cpp:708`、
  `:737`）。所以在本格式里，`has_colors` 对两类表示都成立 -- 每条记录都拥有四个
  颜色字节 -- 随附文件上它对每条记录也都成立，尽管颜色本身是白色。
* `uv_scale` / `uv_bias` 取自 `decode_info_index` 指到的那条解码信息；当前写入方
  把这个索引设成这一行自身的编号（section 4）。读取方按这个字段取值，不替它做假
  设。

### 8.3 已解码体素表示上的砖块数组

`Geometry` 携带两个数组：`brick_counts`（`int32`，这个表示每块砖一个条目，求和得
到 `vertex_count`）和 `voxel_brick_index`（`int64`，每个体素一个条目，给出拥有它
的砖的索引）。两者对网格表示都是空的。这两个数组互为逆运算，因此：

    np.repeat(np.arange(len(brick_counts)), brick_counts) == voxel_brick_index

这个等式对每个体素表示都成立；一块砖要达到 `brick_counts == 64`，唯一的途径是占
用掩码解码后 64 位全部置位。

同一次遍历还产出另外两列，描述的是一块砖占据的范围，而不是打包时装下它的那个
4x4x4 区块。`brick_origin`（`int32`，`(N, 3)`）是 `position_and_max` 里的 19 位
有符号原点，以网格单元计；`brick_extent`（`int32`，`(N, 3)`）是 `block_max`。于
是这个范围是：

    brick_origin <= offset < brick_origin + brick_extent

这个不等式逐轴成立。`block_max` 用两个位加一存储，所以每个分量都是 `1..4`。解码
出零时，`render/voxel._brick_rows` 直接拒绝，而不是放宽标准去猜一个值；携带体素
却没有砖块行的表示同样拒绝，而不是凭空补一个 `4x4x4` 画出来。

砖块 `b` 拥有的那些体素，网格偏移可以用
`np.rint(position / lod_error - 0.5) - brick_origin[b]` 还原，不必依赖浮点容差。
随附资产还满足一个更紧的恒等式：

    brick_extent[b] == max(offset) + 1   (per axis)

它在每块砖上都成立。测量覆盖了 A/B/C/D 的全部 180,974 / 169,142 / 37,004 /
21,401 块砖：存储的 `block_max` 每块砖都等于掩码自身的范围，也没有一块砖的掩码在
任何轴上留出一条空通道，所以原点落在最低的已占用单元上。这比一次测量给出的结论更
强：`blockBounds` 数前导零和尾部零，从掩码推出范围
（`Encode/AssemblyTreeEncode.cpp:426-441`，在 `:465` 应用、在 `:470-471` 打
包），`voxelsToBricks` 再把原点设为这个材质在区块里那份份额中最低的已占用单元
（`Representation.cpp:603`）。但这仍然算不上*读取方*保证：`block_max` 超出掩码的
文件照样能解码，渲染器也会照存储的原样画出那个范围。

范围*内部*有空位是常态。A 的平均砖块盒装 27.98 个单元，只占用其中 5.63 个；B 是
28.99 对 5.80，C 是 27.08 对 5.75，D 是 29.04 对 5.84。这些文件里没有一块砖是装
满的，也没有一块是空的 -- 所以砖块视图会涂成实心，体素视图只画出稀疏的几处。两块
砖的范围还能彼此交错，因为原点不必落在范围所遵循的格点上（三个轴都是 4 的倍数的
原点占 8.4 / 8.8 / 7.4 / 8.9 的比例）；于是这些盒子会在两块砖都不占的单元上重
叠。要注意：一个跨两种材质的 4x4x4 区块会变成两条砖块行
（`Representation.cpp:556-560`，那里砖块集合以区块*和*材质为键），所以“砖块”指的
是一个区块内材质同质的连续段，不是区块本身。
### 8.4 双面材质

材质名是这个文件携带的唯一双面提示，所以 `MaterialTable` 只在构建时解释它一次：
名称里有子串 `twosided`（不区分大小写）就意味着双面。传进来的
`MaterialParams.double_sided` 是三态的，`None` 表示没有给出取值；从
`MaterialTable` 交出去的每一组参数都持有一个确定的 bool。材质编辑器或预设给出的
显式 bool 原样保留，不去覆盖它。读取方取 `MaterialTable.double_sided(index)`，不
去看名称。

format 5 里的任何改动都不改变这一点。随附资产的名字仍然带着这个提示：名字就是材
质 prim 的完整 USD 路径，A 里是
`/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material` 与
`/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material`，B 的根下同样两个，C 与
D 里也是这一对。四个文件的 `num_materials` 都是 2，名字块以 NUL 补齐到 4 bytes
的整数倍（`AssemblyTreeResources.cpp:138-150`）。

### 8.5 盒与球只读取，绝不重新推导

这一节会静默失败的变更正是并集规则：盒过紧就直接丢弃几何体，不抛异常。构建者在节
点结构的上方写明过这一点（`AssemblyTreeResources.h:46-48`："边界、LOD 边界与误差
都在装配空间中。一个节点的盒与 LOD 球，是它各子节点加上这个节点自身携带的每一个
表示的并集"），随附数据展示的则是节点自身的贡献，不只是子节点的：

| 资产 | 带子节点的内部节点 | 比子节点盒并集严格更宽的盒 | 最差松弛 | 严格大于子节点所需值的 LOD 球 |
| --- | --- | --- | --- | --- |
| A | 1,186 | 20 | 0.86225（节点 834） | 270 |
| B | 792 | 20 | 0.94512（节点 557） | 184 |
| C | 622 | 21 | 0.42446（节点 258） | 101 |
| D | 150 | 1 | 0.13504（节点 129） | 32 |

这些例子里的每个节点都恰好携带一层体素层级，也就是承载那个更宽盒的"自身表示"。读
取方可以依赖什么、不可以依赖什么：

* **可以**：子节点的盒在父节点的盒之内，子节点的 LOD 球在父节点的 LOD 球之内。全
  部四个资产的每一条父子链接都实测过：零违例。
* **可以**：`bounds_min`/`bounds_max`/`lod_sphere` 已经在装配空间里
  （`AssemblyTreeResources.h:46`），所以剔除时不需要实例矩阵。Section 6 给出了这
  条规则的空间依据。
* **不可以**：从子节点推导节点的盒，不管走并集还是其他任何途径。上文的 20 / 20 /
  21 / 1 个节点就是反例：视锥测试只用子节点构建，就会把它们自己的层级剔除掉。
* **不可以**：假定叶节点的盒等于它的网格行变换后所得点集的盒。这四个文件都不是如
  此：把每个叶节点的盒与实例变换后的网格行逐点比较，1181 / 787 / 618 / 146 个叶
  节点里没有一次相等，节点盒比网格盒最宽出 0.73 / 0.78 / 0.27 / 0.26 世界单位 --
  叶节点自身的体素层级也在并集里。包含关系确实成立：没有任何叶节点的网格盒超出
  节点盒一个浮点 epsilon 以上。测试可以断言包含，绝不可断言相等。
* **不可以**：把头部里的球当成整棵树的球。Section 2.2 实测过：每个资产的头部球都
  小于根节点自身的 LOD 球。

`docs/CONTRACT.md` 10.89 冻结了查看器侧的后果：剔除与包围盒读数用的都是存储的记
录；若某个投影想要更紧的盒，就应声明算出的是近似值，而不是把它称作节点的包围盒。

<!-- naming:keep-begin Appendix B is the retirement inventory: every line names
a retired spelling on purpose -->
## 附录 B. 与 docs/NAMING.md 的对齐

`docs/NAMING.md` 负责词汇表，本文档遵循它：一行存储的几何叫作 *representation*，
绝不叫 *cluster*；这里还能读到的每个 `cluster` 写法，都是本附录刻意点名的对象。
更名已经在产品里落地，所以面向查看器的代码打印出来的就是这些名字：
`representation_space`、`representation_summary`、`representation_dict` 和它里面
的 `representation_index` 键（A57/A59/A16）、`node_voxel_representations` 一族
（A49..A61）和摘要键（B05..B20）。上文 section 1 至 section 8 用的正是这些名称，
没有新增需要更名的写法。构建者自己的用词仍归构建者：`PackedRepresentation`、
`PackedInstance`，还有拿 "part" 指代实例背后的源网格（W4/W5） -- section 4 之所
以对照记录书写、section 6 之所以对照查看器对象书写，原因就在这里。

format 5 这一轮在这里改的是那份契约的一组*值*，不是它的词汇。每一项都是
`docs/NAMING.md` 按当前格式还缺的一处更正；行号标识指出该去哪里看，裁定本身留在
原处。

1. **A04** -- `CLUSTER_FLAG_VOXEL` 那一行，以及它的后继写法
   `REPRESENTATION_FLAG_VOXEL`。format 5 根本没有种类标志：`type` 就是普通
   `uint32`，网格写死字面量 `0`、体素写死 `1`（`AssemblyTreeResources.h:84`），
   写入方传进来的也是这些字面量而不是标志字
   （`Encode/AssemblyTreeEncode.cpp:684`、`:716`）。这一行只是过时，不是更名；两
   种写法对应的常量都不存在，也就无从更名。Section 4 列出这两个值，section 3 没
   有标志行。
2. **A06** -- 句子 "Byte offset 60 in the 76 byte node record is unchanged"。记
   录仍是 76 bytes（`AssemblyTreeResources.h:65`）；字段已经不在 60。format 5 里
   `meshRepresentationIndex` 位于 64，因为 `instanceIndex` 前移到了它前面
   （`:60`、`:61`），这两个偏移正是 `container.py:NODE_DTYPE` 里的那一对。名称裁
   定依然成立，偏移那句不再成立。
3. **A120** -- fixture 里把 `CLUSTER_DTYPE`、`CLUSTER_FLAG_VOXEL` 和
   `cluster_space` 列表打包在一起的那一行。前两项跟着 A03 与 A04 处理，标志那一
   半便随上文第 1 项一起消失；空间的 *值*仍是本文档 section 6 描述的那组派生值，
   这一行也已经把这一点记成 `"part"` 变为 `"local"`。
4. **A123** -- 句子 "`ELEMENT_SIZES` values are already v4 (`(1, 52, 76, ...)`
   at :99)"。定位符已经漂移（本分支上 fixture 的表位于
   `tests/fixtures/synth_atree.py:228`，归属方为 dev8），而且这些值是十二个尺
   寸，对应的布局已不存在。format 5 有十一个数组，元组
   `(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)` 逐字等于 `kElementSizes`
   （`AssemblyTreeResources.cpp:58-70`），也正是 section 3 打印的内容。载荷只有
   一个属性流，所以 `mesh_attributes` 和 `voxel_attributes` 不在这个列表上。
5. **W2 与 D17** -- 两张仍以 64 byte 的 `PackedCluster` 作标题的记录表。v5 的记
   录是 56 bytes 的 `PackedRepresentation`（`AssemblyTreeResources.h:82-105`）：
   选网格半边还是体素半边，看的是 `type` 字面量，不是标志；两个属性字段则指向同
   一个流。标题、标题里的字节数和字段行要一起改；section 3 与 section 4 使用的形
   式是 "PackedRepresentation (56 bytes) -- one row per representation"。
6. **1.2 的 `instance` 行、1.3 的首句，以及 B15** -- 几段把当前记录布局算在
   version 4 名下的正文（"v4 still stores `PackedInstance` (52 bytes ...)"、"v4
   removes `PackedInstance::part_index`"、"`builder_version` | DELETE (v4
   header, dev3)"）。实例记录在 format 5 中同样是 52 bytes，同样没有
   `part_index`，头部也没有构建者版本字段（`AssemblyTreeResources.h:82`，
   section 2），所以这些句子讲的内容对当前格式成立，版本却指错了。
7. **点名 v4 排查探针的那些工具行** -- 写这份清单时，5 的 Scope 里有一条注释把
   `tools/_v4survey.py` 与 `tools/_order_scan.py` 算进某个数目；5 中的两条 grep
   配方带着 `--exclude='_v4survey.py'`；7 中的项目符号则把这些探针称作范围之外的
   证据，还问了一句：发布资产扫描会不会递归进入归档的资产树。本分支直接删掉了 v4
   探针 -- `tools/_v4survey.py`、`tools/v4_layout.py`、`tools/_nvab.py` 与
   `tools/_nvdata.py`，在 `README.md` 中记作历史 -- 而且不再有随附工具指向归档的
   资产目录，所以这些行的两半随文件一起消失。引用过这批已删探针的 NAMING 行与
   CONTRACT 句子此后也清理过了 -- dev/21 把 `docs/NAMING.md` 中的两条 grep 配方
   与豁免计数，以及 `docs/CONTRACT.md` 10.64 与 10.84 中的仪器段落，都改成了带日
   期的读数。这四个名字如今在那些文件里只作为已退役的工具出现。

<!-- naming:keep-end -->

## 附录 C. 留给负责人的开放问题

1. **覆盖度字节。** `voxel_opacity` 开启时，`AssemblyTreeResources.h:215-218` 把
   覆盖度写进 `color.b`，`AssemblyTreeDefinitions.h:27-29` 却把它放进 alpha 通
   道；而构建者代码里，根本没有一处把覆盖度写进颜色（section 5.0）。查看器应当选
   哪种：(a) 在所有位置忽略 `b`；(b) 仅当 `voxel_opacity` 为 1 时，才把 `b` 读作
   覆盖度；还是 (c) 以"上游写入之前无法表示"为由拒绝这样的文件？四个随附资产的
   `voxel_opacity` 都是 0：alpha 字节在每个网格行都是 255，在体素行则是分级的覆
   盖度（section 5.2）。所以这三种做法今天选哪一种都安全；可一旦出现不透明度烘
   焙，三者的结果就会分叉。
2. **未定义的头部位。** `docs/CONTRACT.md` 10.88 给出了双向裁定。一半是拒绝：已
   知集合之外的 `flags` 位一律拒绝 -- `ContainerHeader.validate` 与
   `cli/_fallback.py:_parse_header` 如今都这么做，四个资产的 `flags` 又都是 1，
   其他取值根本碰不到。另一半是不拒绝：位序达到或超过 `num_materials` 的
   `voxel_materials_mask` 位**不**拒绝，因为文档把头部字段说成现存材质范围的并集
   （`AssemblyTreeResources.h:196-197`），而唯一的写入方也只是对这些范围做一次无
   条件 `|=`（`Encode/AssemblyTreeEncode.cpp:743-744`）。随附的四个文件掩码都是
   `0x3`、`num_materials` 都是 2，所以 10.88 的两半各自需要的都不是资产，而是一
   个 fixture。fixture 归 dev8 所有；format 5 的属性数组如今就是 section 3 的那
   十一个，所以 fixture 表必须删去两行和一个尺寸
   （`tests/fixtures/synth_atree.py:ELEMENT_SIZES`）。
3. **文件尾部多余字节。** 10.88 已裁定，也已经落地：两侧都直接拒绝，消息里点明全
   部三个数值（`container.py:decompress_payload`、
   `cli/_fallback.py:_parse_payload`），同时如实写明了边界 -- 压缩尾部经
   `lz4.frame` 观测不到，`lz4.frame` 会静默丢弃尾部垃圾，所以这条保证覆盖两类文
   件：每个未压缩的文件，以及每个解码长度超出承诺值的压缩文件。section 7 陈述了
   这一点；section 7 本身也是 format 5 重写保留下来的内容。构建者自己那版检查，
   就是 `AssemblyTreeResources.cpp:396` 处的游标相等判断。
4. **LOD 顺序的严格程度。** 10.82 裁定：节点跨度内部，步长递减就拒绝，相等则不拒
   绝。这种容差在 format 5 资产上观测不到：叶节点跨度的 10,716 对相邻关系全部严
   格递增（A / B / C / D 分别为 4,925 / 3,122 / 2,186 / 483），并列 0 次、递减 0
   次；每个内部节点的跨度又恰好只装得下一个代理条目，任何比较都碰不到它。于是
   10.82 冻结的那条拒绝 -- `container.py:validate_tree` 与
   `cli/_fallback.py:_check_voxel_spans`，两者都点明节点、字节偏移和那两个值 --
   如今只能靠 fixture 触发；想触发并列那一半，还得在 fixture 里刻意造出一段各档
   全相等的 LOD 层级。 10.79 的排序照旧不会出现在 `core/model.py` 和降级镜像里：
   `cli/_fallback.py:representations` 遍历存储的跨度，原样陈述那个顺序，只报告
   无序，不修正它。
5. **`decode_info_index` 的恒等关系。** 在 format 5 资产上重新实测：全部 1,231 /
   837 / 639 / 167 行里，这个字段都等于所在表示自己的行索引；解码信息数组每个表
   示恰好只有一个条目，写入方也无条件填满。读取方该不该依赖这一点 -- 对不符者一
   律拒绝 -- 还是继续跟着字段走？section 4 的建议是跟着字段走、不做拒绝，因为头
   部和数组表都没有任何东西承诺这种巧合。
6. **读取侧引用放在哪里。** 本文档用路径加行号引用构建者文件。行号会移动；尺寸由
   `static_assert` 锁定，偏移由字段顺序锁定，而那些源码不在当前代码库中，所以引
   用保持原样。读取侧则锚定在这条事实所属的符号上 -- 比如 `validate_tree` 的第 4
   阶段，而不是只给一个行号区间。这样一来，一次合并挪动了某个函数，跟着挪的是定
   位符，不是论断。这一点在这一轮尤为重要：`container.py`、`resource.py`、
   `model.py` 与 `cli/_fallback.py` 正围绕 format 5 重写，本文档也正围绕构建者重
   写。`docs/CONTRACT.md` 10.91 冻结了引用形式，10.90 冻结可见的字符串。
7. **section 5 的法向一致性统计没有重跑。** Section 5.1 至 Section 5.2 如今只保
   留 format 5 字节直接显示的内容：alpha 分布、八面体对只解码出一个坐标轴的行占
   比，以及 `byte == 128` 情形的缺席。较早的两项测量 -- 体素法向与同一表面点的网
   格法向对比、按层级的覆盖度十分位 -- 基准用的是已退役的那代资产。要重跑这两
   项，就得对新行做一遍最近邻遍历，而门禁运行用的解释器做不到这一点（那里没有
   `scipy`）。要么把这个依赖加入测量配方，要么把这项比较从 section 5 的契约中删
   去；已文档化的规则并不依赖这项比较，依赖它的只是论述的侧重点。
8. **版本考古按裁定移除。** 追踪"上一格式中仍然成立的内容"的那一节，连同 v3 到
   v4 的那张单表对比，都按删除处理，不作更新：format 4 与 format 3 在本仓库没有
   读取方，门禁直接拒绝它们，那些小节测量的归档资产目录，如今也不再有任何引用。
   原先放在那里的内容各有去处：要么成了 section 1 至 section 8 里的规范性语句，
   要么成了本附录里的一条。`tools/` 下已退役的排查探针，在 `README.md` 与
   `docs/CONTRACT.md` 的工具裁定中列为历史，不再保持可运行。把合成 fixture 重建
   到 format 5 是 dev8 的任务，不是本文档的任务。
