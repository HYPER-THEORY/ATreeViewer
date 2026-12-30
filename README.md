# ATreeViewer

面向已烘焙 Assembly Tree `.atree` 资产的查看器与工具集。一份资产记录的是一棵樱桃
树，共 146 个实例，以二进制层级存储；节点携带 **表示** -- 体素 LOD 层级与三角网
格 -- 由 numpy 解码、wgpu 绘制。

本项目由 Claude Fable 5.2 生成。

## 记录状态

本页与 `docs/` 之下共有四组引用，都指向已退役的路径。它们都是历史内容，不是在用
的指针；留在原处，是因为记录的是曾经实测到的东西，而不是当前可运行的东西：

- 排查记录集已删除：整个 `docs/review/` 目录（审计报告、一次性探针脚本、方括号日
  志），外加 `docs/order_impact.md` 与 `docs/v4_gaplist.md`。在用的文档只剩四
  份：`ARCHITECTURE.md`、`CONTRACT.md`、`FORMAT.md` 与 `NAMING.md`。已退役的文本
  可在 git 提交 `c8ed955` 里读到。
- format 4 调查用过的一次性排查探针，已随 format 5 迁移一起从 `tools/` 退役：
  `tools/_v4survey.py` 与 `tools/v4_layout.py`（v3/v4 布局勘察）、
  `tools/_nvab.py` 与 `tools/_nvdata.py`（法线通道的临时比对）。这四个探针都没有
  在用的消费方。留下来的检查分两类。一类是门禁：`tools/_scan.py`、
  `tools/_order_scan.py`、`tools/_mip_scan.py`、`tools/_ladder_scan.py` 与
  `tools/_run_audit.py`，全部读取 format 5 布局；另一类是维护中的工具：
  `tools/check_ascii.py`、`tools/check_py310.py`、`tools/visual_acceptance.py`、
  `tools/pixel_baseline/` 与 `tools/outward_freeze.json`。历史命名记录表
  `tools/_rename.py` 与 `tools/_apply_naming.py` 保留了下来，作为这次重命名的记
  录。删掉的探针可在 git 提交 `cb81dee` 里读到；命名行与契约行曾把它们当作可运行
  项引用，此后都已清除，所以这四个名字在 `docs/NAMING.md` 与 `docs/CONTRACT.md`
  里都只表示已退役的工具。
- `tests/test_ui_app.py` 按用户决定退役，因为它会启动一批相互独立的 GUI 子进程。
  提到这个套件、104 个用例或运行耗时的句子，描述的都是那次改动之前的代码库。这个
  套件的需求证据已经挪走：需求行 4.3 现在指向
  `test_ui_docks.TestEmptyViewportResize`，行 1 的缺口注记现在指向
  `test_ui_docks`；已退役套件承载的启动窗口姿态回读，也没有在用的用例了（记录在
  `tests/test_cli_end_to_end.py` 的 `REQUIREMENT_GAPS` 注释中）。
- 时间叙述里的 `[cache/tmp/pNN_*.txt]` 标签是临时运行日志，不是归档。磁盘上只剩
  四个 `p10_test_*.txt` 文件；本页引用的 `p14`、`p15` 与 `p16` 日志，写进过一个
  后来被清理掉的工作目录。所以下文每个方括号标签，标出的是某个数字出自哪次运行，
  而不是读者能打开的文件。这一波能重新取样的读数都已重取，句子也会说明这些数字属
  于哪个代码库。

本仓库由四个并行的 worktree 按 [`docs/CONTRACT.md`](docs/CONTRACT.md) 构建，这份
契约是有约束力的接口规格。

## 状态

实测以合并后的代码库为基准（契约第 6、9、10 节），而不是以计划为基准：

| 层 | 状态 |
|-------|-------|
| 容器格式读取器、CLI、测试框架、合成资产生成器 | 已完成，自测通过 |
| `atreeviewer.core` 资源模型（dev1） | 已合并，`load` 经 `AtreeResource` 读取 |
| `atreeviewer.render` wgpu 渲染器（dev2） | 已合并，`render` 在 GPU 上绘制并回读像素 |
| `atreeviewer.ui` Qt 控件（dev3） | 已合并，offscreen 冒烟测试驱动 `MainWindow` |
| `atreeviewer/app.py` 应用外壳（dev3） | 已合并，`python -m atreeviewer` 打开窗口并返回 dev3 自己的退出码 |

CLI 不会提前导入任何同级模块：`atreeviewer/cli/**` 要等到调用时才会解析
`atreeviewer.core.resource`、`atreeviewer.core.camera`、
`atreeviewer.render.channels` 与 `atreeviewer.render.renderer`，并在
`stats.backends` 里报告实际找到了什么。内置读取器与 CPU 桩只能分别经由
`--fallback-reader` 与 `--stub-renderer` 启用，永远取代不了默认路径
（`tests/test_cli_end_to_end.py` 从两个方向都证明了这一点）。

契约中其他套件尚未交付给本分支的成员，会实时探测出来，并由自检打印；CLI 拒绝伪
造，而是用一个归属方和一个节号挡住受影响的断言，绝不放松。自契约 10.9 起，阻挡文
本由同一份探测结果组装而成，并点名会话里实际绑定的那个渲染器或表；一旦阻挡的原因
只是字面量，或未交付记录表与探测不一致，`tests/test_static_checks.py` 就会让构建
失败。本页测量的代码库是 main `9f178e9`，其中包含：契约 10.8 的重切、10.21 的批
准与 10.22 到 10.25 的裁定；dev4 的第 8 与第 10 阶段提交；dev3 的第 9 到 12 阶段
工作；dev1 的 core 严格性提交 `331dbf7`（这笔提交的时间戳晚于它自身的合并时间，
直到事后作为 `94e3e9c` 才进入 main，并在契约 10.29 里经过审计）。这里还有 dev4
的第 13 与第 14 阶段记录重排，附带契约 10.30 派发、按 10.31 裁定合并的第 14 阶段
负载见证读数（witness）`4a5ee27`/`80e5429`/`cb53207`。再往上的 main 还有 dev4 的
第 15 阶段分支提交 `40514a5`、那一对见证读数，以及 10.31 派发的 cli 修剪。在这个
代码库里，全部八条未交付记录都读作 RESOLVED，挡下的表为空，所以这个机制此刻没有
可报的内容。

需求 1 到 8 在下文的覆盖映射表里各占一行，那张表位于 `Commands` 一节；某一行一旦
丢掉动词、测试、验收帧或声明的理由，`tests/test_static_rules.py` 就会让运行失
败。交付的运行就是 `tests/selftest.py` 的默认调用；`--quick` 与 `--full` 仍是同
一套套件，只是删去或加入用例。摘要会列出这次运行没测哪些用例；每个记录数字的旁
边，还会配对打印契约 10.30 与 10.31 的负载见证读数。

### 格式与词汇范围

先读这一段，再读下面的命令表与捕获的回复：这里列出的裁定已经冻结，五个要点全是已
落地的代码。其余内容曾是 wave-1 的缺口清单，已在 `56b44a5` 的文档裁剪中退役。

* **只有一个格式版本。** 读取器里写着 `SUPPORTED_FORMAT_VERSIONS = (5,)`
  （`atreeviewer/core/container.py:38`），内置后备读取器又在
  `atreeviewer/cli/_fallback.py` 里另存了一份副本。因此，携带其他版本的文件 **一
  律拒绝，而不是降级**：拒绝时会报出两个数字 -- 文件实际携带的那个，和本构建读取
  的那个：`... this build reads format 5`（`ContainerHeader.validate`、
  `FallbackResource._parse_header`）。没有降级路径，没有兼容性分支，也没有读取旧
  资产的计划。头部长度在这里同样不算判别依据：十一项计数加一张固定的元素尺寸表，
  足以描述一个本构建并不读取的载荷，所以拒绝陈旧文件的依据只有版本字段本身
  （`docs/FORMAT.md` 是字节层面的权威）。
* **随包发布的资产只有四个文件。** 扫描只深入一层目录：`find_assets` 在
  `assets/yoshino_cherry_01` 里用 `ASSET_GLOB = "*.atree"` 做 glob
  （`resource.py:ASSET_GLOB`、`find_assets`），不会走进子目录，因此只返回顶层那
  四个资产；`tests/test_core_format.py:test_find_assets` 把这个数量硬性锁定为
  四。每个套件、每次测试框架调用、每份像素基线遍历，触及的恰好都是那四件。
* **LOD 0 是最精细的层级。** 节点的表示列表按容器存储顺序返回，从细到粗，网格排
  在所有体素层级之后。所以这个列表按 `lod_error` 看并不单调，末尾的元素也不是最
  精细的（`docs/CONTRACT.md` 10.79）。两端都按值命名，即 `finest_voxel` 与
  `coarsest_voxel`；并列时取 LOD 索引最小的那个；禁止按列表位置取元素（10.80、
  10.81）。两个读取器都已把这条落地，且各自点明自己遍历的顺序：
  `core/model.py:HierarchyIndex.representations`（def `:684`）返回存储顺序并禁止
  排序，`cli/_fallback.py:representations` 则按这个顺序遍历。
* **`part` 与 `cluster` 作为查看器名词已退役。** 查看器里指代可绘制对象的词是
  `representation`；文件里的行沿用构建器的名字，映射由 `docs/FORMAT.md` 负责（拼
  写归 `docs/NAMING.md`，打包归 `docs/CONTRACT.md` 10.87）。这次重命名不挪动任何
  字节：载荷由头部的十一项计数和一张固定元素尺寸表定位，绝不依赖名字。
* **绘制空间的取值是 `local` 与 `assembly`。** `render/geometry.py:91-93` 给出取
  值表，`normalize_draw_space`（`:909-925`）拒绝其他任何值，而不是悄悄把它当成另
  一个空间；这和上面的重命名出自同一次提交（10.86）。

这份清单以下的正文受两点影响。捕获的 JSON 回复、以及引自
`atreeviewer/cli/protocol.py` 的命令说明，都记录于 10.79 的顺序翻转与 10.86 的空
间重命名之前。所以在已退役的行键旁打印 `"space": "assembly"` 的回复，或数字仍从
粗糙端计数的 `node %d voxel LOD %d` 标签，都是对本页所测代码库的如实记录，并不是
目标词汇。dev4 会随那次翻转提交重新记录它们；需求矩阵的行由
`tests/test_static_rules.py` 依据 `tests/test_cli_end_to_end.py` 中的映射数据锁
定，那些单元格也会在那次提交里一起改动，这里刻意不动。

## 安装

Python 3.10 或更新版本。开发用 3.13，`tools/check_py310.py` 保证每个文件在 3.10
上依旧有效。

```
pip install -r requirements.txt        # exact measured versions
pip install -e ".[gui]"                # plus PySide6, wgpu, rendercanvas
```

无头路径只需要 `numpy`、`Pillow` 和 `lz4`。压缩容器（flags 位 0，每一件随包发布
的资产都在其中）需要 `lz4`。本包没有安装时，`atreeviewer/_deps.py` 与 CLI 读取器
会退回到已解包的 wheel，去 `ATREEVIEWER_PYDEPS` 或第一个
`<ancestor>/cache/pydeps` 目录里找，所以普通检出什么都不装也能用。未经询问，绝不
要往系统解释器里安装东西。

## 运行

```
python -m atreeviewer                      # the GUI shell (dev3), --load/--width/--height pass through
python -m atreeviewer --exit-after 3000    # GUI only: the live window closes by itself after 3 s
python -m atreeviewer --info               # which backend each layer resolves to
python -m atreeviewer --cli --json-stdio   # the CLI facade, one JSON reply per line
python -m atreeviewer --cli --info         # same facade, one command from argv
python -m atreeviewer.cli --load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree \
    --json-stdio
python -m atreeviewer.cli --command "load path/to/tree.atree" --command info
python -m tests.selftest                   # the whole self test: 1190 pass, 0 fail, 0 error, 8 skip
                                           # in 32.51 s of the 50 s guard contract 10.8 set for it,
                                           # measured 2026-12-21 offscreen (the 36.12 s this line
                                           # carried was the run before the shipped-bake count
                                           # assertions were retired, and contract 10.92 still
                                           # records the run that stopped past the guard on e11385d:
                                           # 52.38-55.68 s, exit 3, 2026-12-14)
```

路径可以加引号（`load "C:/some path/tree.atree"`），一行里也能用 `;` 分隔多条命
令。反斜杠从不充当转义符，Windows 路径无需加倍。退出状态：`0` 表示每条命令都成
功；`1` 表示至少一条回复是 `ok:false`；`2` 表示会话无法启动（输入不可读、参数非
法）；`3` 表示自检超出时间预算，或 GUI 外壳缺失。GUI 分支返回的是
`atreeviewer.app.main` 自己的退出码，所以 dev3 定义的 `3`（无控制器）与 `4`（无
渲染器）会原样透传出来。

GUI 分支转发的内容恰好是 `atreeviewer/__main__.gui_argv`：`--load PATH` 和
`--exit-after MS` 只有键入时才会带上，`--width`/`--height` 则每次必带。宽高两个
标志自带 argparse 的默认值，所以哪怕不带任何参数跑一次 `python -m atreeviewer`，
也会显式发出 `--width 1280 --height 800`；这两个值就是 dev3 自己的
`DEFAULT_WIDTH` 与 `DEFAULT_HEIGHT`，打开的窗口和 dev3 本来要构建的那个完全相
同。`--exit-after` 是契约 10.7 的自动化启动开关：窗口归 dev3 管，会把延迟钳制到
`atreeviewer.app.AUTO_EXIT_MAX_MS`（5000 ms）以内，所以再长的请求也终究会自行关
闭。dev3 自己的套件用 `ATREEVIEWER_GUI_EXIT_AFTER_MS` 驱动同一行为，这个环境变量
不依赖入口点。

### Reply envelope -- 回复外层结构

每行恰好一个 JSON 对象，ASCII，键序固定：

```
{"ok": true, "cmd": "info", "data": {...}, "ms": 1.42, "err": ""}
```

`ok` 是布尔，`cmd` 回显命令名，`data` 是对象，`ms` 是这条命令的实测时长，`err`
是一行 ASCII 消息。`ok:false` 的回复一定带有非空的 `err`；诊断信息走 stderr，绝
不进 stdout。

这一行是 strict JSON，既不含 `NaN` 也不含 `Infinity`，命令索要的数字必须保持有限
（finite）：`nan`、`inf`、`-inf` 与 `infinity` 都会在参数处直接拒绝，不会带进会
话（契约 10.76）。若有非有限值从别处混进外层结构（envelope），这条回复就会转为失
败，并点名是哪个字段携带了它。
### Commands -- 命令

| 命令 | 参数 | 结果 |
|---------|-----------|--------|
| `ping` |  | 存活检查，返回进程时间 |
| `load` | `<path>` | 解析一个 .atree 文件，同时重置会话 |
| `load_async` | `<path>` | 在后台开始解析，就绪与否由 info 和 wait 报告 |
| `wait` | `[timeout_s]` | 阻塞等待后台加载结束 |
| `info` |  | 已加载资产的容器头部与数组表 |
| `describe` | `[node] [representation]` | 资产详情、节点摘要与表示摘要 |
| `nodes` | `[limit]` | 节点列表，附上子节点、实例和表示的计数 |
| `node` | `drawn \| draw <node...> [subtree] \| undraw <node...> [subtree] \| toggle <node...> [subtree] \| draw all \| draw none` | 绘制集合：视口持有的就是这一份列表，初始为空，任何操作都不级联 |
| `representations` | `<node>` | 这个节点的表示，按容器的存储顺序排列 -- 最细的体素在前，网格最后（10.79、`HeadlessController.representations`）；`index` 是这一行在这份列表里的位次，`pick <number>` 也先按这个位次解析 |
| `select` | `<node...>` | 替换选择集；不带参数就清空 |
| `unselect` | `<node...>` | 从选择集里移除这些节点 |
| `pick` | `[index-or-label] \| <node> <index-or-label>` | 指定要绘制哪个表示：只给参数时作用在已选节点上，参数前面加一个节点就作用在这个节点上，不给参数则恢复该节点的默认表示 |
| `channel` | `[name]` | 读取或设置可视化通道 |
| `vertex_color` | `<raw\|semantic>` | 顶点颜色通道怎么解释 |
| `voxel_backend` | `<hardware\|compute>` | 体素表示用哪个后端绘制 |
| `voxel_granularity` | `<voxel\|voxel_brick>` | 每个画出来的体素盒代表什么：一个占用格子，还是一个存储砖块 |
| `debug` | `<layer\|all\|none> [on\|off]` | 切换一个调试叠加层 |
| `highlight` | `[on\|off]` | 把当前选中节点自身的表示在所有几何之上再叠一层半透明主题绿，遮挡不住它；默认关闭，不写进持久设置，与 `debug` 的叠加层互不相干 |
| `arp` | `[key] [value] \| reset [key\|all]` | 高级渲染管线（ARP）：不带参数读整张参数表，只给一个键就读那个键，给键和值就设它，`reset` 回到声明的默认；先下发再记录，被拒绝的值不会改写表 |
| `camera` | `fit\|orbit <dx> <dy>\|pan <dx> <dy>\|zoom <delta>` | 驱动轨道相机 |
| `render` | `<width> <height> [png_path]` | 离屏绘制一帧并测量像素；什么都没加载时照样应答，那一帧就是背景渐变 |
| `material` | `list \| show <i> \| models \| autoload [dir] \| <i> load <t3d-path> \| <i> model <name> \| <i> param <name> <value...> \| <i> reset \| <i> map <bc\|normal> <path> \| <i> clear_map <bc\|normal> \| <i> alpha_clip <value> \| <i> double_sided <on\|off>` | 材质编辑；`load` 把一个 `.T3D` 材质实例应用到这一行，`autoload` 扫描旁边的 `Material` 目录并按行匹配（规则在下面的 `autoload` 一段） |
| `tab` | `new <hierarchy\|viewport\|material\|advanced_render> [title] \| list \| hide <index> \| show <index>` | 标签页模型 |
| `layout` | `<tabs\|split_h\|split_v\|grid>` | 停靠布局模式 |
| `stats` |  | 会话计数器、时间与活动的后端 |
| `help` | `[command]` | 语法摘要 |
| `quit` |  | 离开 REPL |

通道分成两组，正是视口下拉框打印的那两组。顶点组是 `vertex_normal`、
`vertex_tangent`、`vertex_color`、`uv0` 到 `uv3` 和 `material_id`；材质组是
`base_color`、`world_normal`、`roughness`、`metallic`、`specular` 和
`subsurface_color`。不带参数的 `channel` 会报告已加载资产实际能提供其中哪些，所
以缺一条切线流不会被无声地画成一片全黑。只有顶点组取决于文件带了什么：一次烘焙只
产出两个 UV 集就没有 `uv2`，一次烘焙没有颜色流就没有 `vertex_color`。六个材质通
道不取决于贴图，只取决于着色模型，所以哪怕某个材质没有指名任何纹理，它们照样可以
切换：这时这一帧绘制的是写定参数而不是贴图，做法与契约第 5 节处理丢失贴图时一贯
采用的“降级而非隐藏”规则相同。请求一个资产没有的顶点输出，回复就是拒绝，并附上理
由和一份可以改用的列表：

```
channel 'uv2' is not available: the asset has 2 UV set(s) (available: vertex_normal vertex_tangent uv0 uv1 material_id base_color world_normal roughness metallic specular subsurface_color)
```

把同一句话去掉可用列表，剩下的就是每次 `channel` 回复里 `catalog` 中这一行的
`reason`；`available` 仍然是实际能切过去的那个列表。材质通道背后到底有没有一张贴
图，是另一个问题，`material <i> show` 会回答：`base_color_map` 与 `normal_map`
指名文件，字段是空字符串就说明这个通道画的是写定值。

每个材质行都带一个着色模型，哪些参数存在由模型决定。`standard` 是查看器随包发布
时就有的 metallic/roughness 配对；`megaplant_leaves` 与 `megaplant_trunk` 是
Assembly Tree 的两个移植。`material models` 打印每个模型的参数列表和写定取值范
围。一个参数只属于一个模型，所以某一行已经切到叶片材质时，执行
`material 0 param roughness 0.4` 就会被直接拒绝，回复是
`material parameter 'roughness' belongs to standard, not to megaplant_leaves`，
而不是把模型切回去、丢掉叶片材质已有的全部内容。`material <i> load <t3d-path>`
按文件写定的内容原样读入一个材质实例（一个 `.T3D` 文件），把这个移植能识别的部分
写入那一行。回复给出解析出的模型、应用了的取值、在材质旁边找到的贴图文件，还列出
两类参数：没有对应公式的（`ignored`），以及文件指名但属于另一个着色族的
（`applied` 里的 `not_applied`）。后两类不会写进那一行：模型里没有对应公式的滑块
取值会带进每一个预设，还会让这一行无法保存，所以只报告丢弃，不算应用。

```
material 0 load C:/.../MI_Yoshino_Cherry_01_Foliage.T3D
{"ok": true, "cmd": "material", "data": {"index": 0, "name": "MAT_BARK_A", "source": "C:/.../MI_Yoshino_Cherry_01_Foliage.T3D", "material": "MI_Yoshino_Cherry_01_Foliage", "model": "megaplant_leaves", "applied": {"normal_strength": 1.5, "specular_max": 0.55, "translucency_controls": [1.0, 2.0, 1.02], ..., "not_applied": ["roughness_ao"]}, "maps": {"base_color": "C:/.../T_Yoshino_Cherry_01_Foliage_CA.TGA", "normal": "C:/.../T_Yoshino_Cherry_01_Foliage_NT.TGA"}, "ignored": ["Noise Tint Tiling", "Roughness Health Mask", "Health Offset", ...], ...}, "ms": 2.62, "err": ""}
```

这一行会把加载进来的文件名与路径保留为 `source_material`，所以 `material list`
能看出哪些行来自一个写定实例。叶片材质加载进来时带有 `double_sided: true`，因为
这个移植自身的背面规则就是这么定的。一次加载不会往 `.atree` 或 `.T3D` 写回任何东
西：改动只存在于会话里，重新加载资产后就不复存在。

`.atree` 里存的是材质的*名字*，仅此而已：`MaterialTable.from_resource` 抄的就是
`res.material_names`。真正带贴图的文件是烘焙留在资产旁边的旁挂件（`Material/` 目录
里的 `.T3D` 定义与 `.TGA` 贴图）。所以一个贴图齐全的 tier D 资产在 `load` 之后仍然
是 `material list` 两行空串、渲染出一片写定颜色。这不是格式缺什么，而是没有人问过
`Material/`。`material autoload [dir]` 就是那一句问话，而且是**可选**的一句：不带
它，`load` 的行为和像素与今天逐字节一致，这是整条 ARP 交付押住的不变量，也是随包发
布的像素归档在守的东西。

不给目录参数时，扫描顺序是资产旁边的 `Material/`，然后是资产自己所在的目录；给了目
录就只扫那一个目录，不再猜。每个 `.T3D`（大小写两种拼法都收）按名字排序读入，一个
文件读坏了不会取消整个目录，坏文件会连同原因列在 `unreadable` 里。

匹配规则是写死的、可复述的，`autoload` 的回复里就带着这段 `rule`：每一对（行，
`.T3D`）打分，同名同植物的表面词族 +8、词族相反 -8；行的 `double_sided` 判定与实例
的 `TwoSided` 一致 +4、矛盾 -4；实例带来的贴图文件确实存在于磁盘 +2。UE 的槽位名
（`twosided`、`tileable`）不算表面证据，只由正反面色决定；0 分或以下的配对不予绑
定，并照样报告。取最高分，平分先让位给行号小的那一行，再让给排序后靠前的那个文件，
两个平分都印在 `collisions` 与 `contested` 里。`material <i> load <path>` 依旧覆盖
一切，手工写的永远赢。

```
material autoload
{"ok": true, "cmd": "material", "data": {"directory": "C:/.../assets/yoshino_cherry_01/Material", "searched": ["C:/.../assets/yoshino_cherry_01/Material", "C:/.../assets/yoshino_cherry_01"], "explicit": false, "found": [".../MI_Yoshino_Cherry_01_Bark.T3D", ".../MI_Yoshino_Cherry_01_Foliage.T3D"], "read": 2, "unreadable": [], "rule": "each (row, .T3D) pair is scored: ...", "bound": [{"row": 0, "short_name": "TwoSided_Material", "file": ".../MI_Yoshino_Cherry_01_Foliage.T3D", "model": "megaplant_leaves", "score": 6, "reasons": ["name: no surface family in the row slot 'TwoSided_Material' (0)", "sidedness: row is double_sided=True (from name) and the instance says True (+4)", "textures: 2 map file(s) of this instance are on disk (+2)"], "maps_missing": [], "applied": {...}}, ...], "unbound_rows": [], "unused_candidates": [], "collisions": [], "contested": [], "maps_missing": [], "reason": "2 of 2 row(s) bound from 2 instance(s) in C:/.../assets/yoshino_cherry_01/Material"}, "ms": 3.4, "err": ""}
```

行 0 是 `TwoSided_Material`、行 1 是 `Tileable_Material`，而实例叫
`MI_Yoshino_Cherry_01_Foliage` 与 `MI_Yoshino_Cherry_01_Bark`：名字对不上，按字母排
序反而会把树皮贴到树冠上，所以这里由正反面色定夺。绑定之后 `material list` 的那两行
就是真实的 `.TGA` 路径，`channel base_color` 的那一帧不再是单色。

没绑上的东西必须自己说明自己，这是项目里那条“无效开关要讲清为什么”的规矩。空手而归
有四种，回复的 `reason` 按种区分：没有 `Material` 目录、也没指名目录（于是退化去扫
资产自己那一层）；扫的那个目录里没有 `.T3D`；目录里的文件一个都没解析成功；以及文
件读进来了但没有一行和它 agree（这时 `unbound_rows` 给出每行最高到过几分、那几分是
怎么来的）。绑定成功的行如果实例指名了某张贴图而磁盘上找不到，那张图进
`maps_missing`，带上纹理名——这就是“文件在，只是没人找”和“烘焙根本没写”两件事的区
别，契约第 5 节允许后者悄悄退成常数色，但不允许把它和前一种混成一个空串。

UI 的材质面板走同一扇门：`MaterialEditorTab.autoload_materials()` 调这个控制器动词，
把绑定结果并进它自己的行重读与改动日志。面板上*没有*新增按钮，因为
`09_material_editor` 是随包发布的五张像素归档帧之一，而这条能力不需要一次点击就能被
UI 用；要按钮的话应该等 ARP 那一轮像素基线落定之后再谈。

材质表建不出来是错误，不是降级。`load` 会回答 `ok: false`，附上
`building the material table failed (<Exception>: <detail>), so materials cannot be used; the resource names ...`
，那份资源也就根本不予采用，不会留下一个只配置了一半的会话。同理，渲染器在一帧
里拒绝这张表时，回复会说 `the renderer refused the material table (...)`，帧和
png 都不上报。只有在指定之后才丢失的文件不作任何提示，因为那张表本身是好的。
`vertex_color` 在 `raw` 与 `semantic` 之间选（`rgb*(0.6, 0.6, 0.15)`，其中蓝色承
载存储的 alpha）；`voxel_backend` 在 `hardware` 与 `compute` 之间选；
`voxel_granularity` 决定画出来的盒子代表什么（`voxel` 是一个占用格子，
`voxel_brick` 是一个 `PackedBrick` 存下的范围）；`debug` 切换契约 9.2 点名的那六
个叠加层。活动的渲染器无法落实请求时，这几条命令都回答 `applied: false`，不会声
称已经生效；每条回复还带上支撑这个答复的证据：`pending` 说明请求先暂存、等下一
帧；`renderer` 写明会话绑定的类；`wired` 说明 `set_debug_source` 与
`set_debug_selection` 是否已接入数据（契约 10.3，没有来源的叠加层什么都不画）。
`material list` 还额外给出 `table_class`，所以每一次拒绝都能说明探测的是哪个对
象。

`default_representation` 恰好按契约 10.1 冻结的七个键回答，即
`node, representation_index, kind, label, lod_error, is_voxel, space`；`pick` 报
告这七个，再加 `changed` 与 `selected`。不管走哪条路径，它们都是普通 dict：dev1
的 `RepresentationId` 从不跨过控制器边界，因为 JSON 协议和 UI 使用的都是 dict。
`describe` 把 `node_summary` 与 `representation_summary` 从 `AtreeResource` 转发
出来，所以报告字段跟着 dev1 的键集走，而不是手工列一份清单。

`render` 测量它自己绘制的那一帧。回复里带着 RGBA 区块的统计量：覆盖率；从
`#bdc3c7` 到 `#2c3e50` 的天空/地面坡道逐行的端点（按会话自身的相机读出）；还有前
景直方图。所以一次全黑或空白的绘制不会通过，只会失败。一个进程里的第一帧，还要算
上建立适配器与着色器的开销。在最终的提交上用 `--json-stdio` 子进程重新探测，第一
条 `render` 命令在 96x64 实测 1.95 s，在 1280x800 实测 2.14 到 3.08 s，此时驱动
缓存还是冷的。同一条命令在本轮更早那批连续运行的探针里实测只有 1.13 到 1.15 s，
那时驱动已经建好流水线。画面尺寸几乎不重要，重要的是设备状态。当前代码库的子进程
（离屏、四个全新子进程，2026-12-20）第一帧在 1280x800 耗时 3.25 到 3.46 s 才返
回，在 96x64 耗时 3.35 s；其中 `submit_ms` 占 81.1 ms，所以等的是建立，而不是绘
制。在本构建上，此后每一帧在 1280x800 用时 0.136 到 0.139 s，在那次探针里读到
0.06 到 0.08 s（当时绘制本身只用 0.25 到 0.29 ms，如今 `submit_ms` 是 0.341
ms），在 96x64 约 0.002 s，这一点在这里同样成立。直方图这一步先把量化后的每个
RGB 三元组打包进一个 `int64`（`(r << 32) | (g << 16) | b`），再沿一维取出唯一的
行。因为在这块缓冲上，`numpy.unique(axis=0, return_counts=True)` 是一帧里唯一耗
时超过 100 ms 的步骤：在一次实时会话内剖析，它耗时 152.51 ms；单独隔离到一次
1024 x 1024 的回读上重复多轮，最好也要 35.6 ms。换成打包形式，同一处基准实测
0.60 ms，一帧 256 x 256 实测 0.04 ms，还把资产 D 上整个 `_frame_stats` 调用从
150.91 ms 降到 78.00 ms（冷启动）。键、计数与前八种颜色保持不变；颜色频次相同
时，现在按打包值升序决定先后，不再依赖不稳定的排序，因此报出的顺序可以复现。同一
条路径也支撑 `atreeviewer/ui/facade.py` 探测的那两个门面方法
（`render_to_target`、`last_frame_ms`）：挂上目标、绘制、再摘掉，回复里连同实测
像素一起报出 `attached` 与 `draws`。

契约 10.22 的这条裁定把空会话定为一种状态，而不是错误。这条裁定建立在 10.20 的归
属划分之上；CLI 也只在这里区分带资产的会话与不带资产的会话。划分按动词来，而不是
按方便来。什么都没加载时 `render` 照样会回答，并按请求的尺寸画出那道渐变：在一个
全新的 `--json-stdio` 会话上，`render 1280 800 empty.png` 返回 `ok: true`，里面
带着 `"asset": null`、`"items": 0`、`"format": "1280x800x4"` 和一个 `pixels` 区
块。这个区块的各行都落在契约 10.38 的坡道上，按会话启动时的相机算出：顶行 [115,
128, 139]，底行 [63, 80, 96]。`test_cli_empty_session.EmptySessionWireTest` 从线
上回读到的就是这些值。视口标签页走门面方法 `render_to_target`，返回的是同一帧；
但 `render_to_target` 不是 REPL 动词，所以 REPL 的回答照旧是
`unknown command 'render_to_target'`，与以往完全一致。这一对就是控制器里的
`FRAME_VERBS`；`EmptySessionFrameTest` 证明这两个入口返回相同的签名。那十四个数
据动词（`channel`、`debug`、`describe`、`info`、`material`、`node`、`nodes`、
`pick`、`representations`、`select`、`unselect`、`vertex_color`、
`voxel_backend`、`voxel_granularity`，恰好就是
`HeadlessController.REQUIRES_ASSET`）逐字保留那句拒绝：
`no asset loaded, run 'load <path>' first`。要是 *第一次* 解码还没结束就请求一
帧，同样会被拒绝，回复是 `a load is still running, run 'wait' first`。在第一帧被
请求之前，会话里不存在任何 wgpu 设备：一个空的 REPL 会话在这里 0.20 s 就给出第一
条回复（下面第 10 阶段的探针读到 0.17 s），此后无论回答多少个动词都保持零设备；
`EmptySessionPostureTest` 就是对照设备缓存来检查这一点的。要是机器上一个适配器也
枚举不出来，两个帧入口都只用一行回答，写明原因（
`no wgpu device (a missing driver or adapter is a failure, not a skip): RuntimeError: ...`
），没有 traceback、没有 png，也没有渲染器；同一个类把
`atreeviewer.render.device.get_device` 换成一个必然拒绝的实现，为的就是证明这一
点。

空会话，取自本次检出，走同一种传输，什么都没加载。除下面几项外都是逐字记录；这几
项在下方区块里也按其被省略的样子呈现：`debug_layers` 映射；这一帧现在发布的
`view` 与 `proj` 矩阵；submit/readback/stats 的划分；这一帧回答时携带的
`renderer_notes` 内容；一对 `foreground_levels` 与 `foreground_histogram_cap`
（它们说明八桶直方图把这一帧的多少部分排除在外）；若干尾部键；还有 png 目录：

```
$ python -m atreeviewer.cli --json-stdio
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"resource": "none", "camera": "none", "renderer": "wgpu", "channels": "atreeviewer.render.channels", "materials": "core", "python": "3.13.11"}, "loaded": "", "tabs": 0, "selected": [], "loads": 0, "renders": 0, "errors": 0, "metrics": {"frames": null, "last_frame_ms": null, "adapter": null, "geometry_uploads": null, ...}, "session_s": 0.005, ...}, "ms": 5.2168, "err": ""}
render 1280 800 empty.png
{"ok": true, "cmd": "render", "data": {"width": 1280, "height": 800, "renderer": "ViewerRenderer", "backend": "wgpu", "asset": null, "items": 0, "gpu_ms": 77.388, "ms": 1456.997, "channel": "vertex_normal", "vertices": 0, "indices": 0, "geometry_notes": [], "pixels": {"width": 1280, "height": 800, "coverage": 0.0, "covered_pixels": 0, "signature": "a69f61e1ea53226d", "foreground_signature": "da39a3ee5e6b4b0d", "foreground_histogram": {}, "top_row_rgb": [115, 128, 139], "bottom_row_rgb": [63, 80, 96], "background_top": [116, 128, 139], "background_bottom": [63, 80, 96], "max_background_deviation": 1, "background_rows": 800, "mean_rgb": [88, 102, 116], "format": "1280x800x4", "source": "renderer"}, "png": ".../empty.png"}, "ms": 1552.921, "err": ""}
describe 0
{"ok": false, "cmd": "describe", "data": {}, "ms": 0.0099, "err": "no asset loaded, run 'load <path>' first"}
nodes 2
{"ok": false, "cmd": "nodes", "data": {}, "ms": 0.0042, "err": "no asset loaded, run 'load <path>' first"}
quit
{"ok": true, "cmd": "quit", "data": {"bye": true}, "ms": 0.0064, "err": ""}
```

`stats` 从另一面印证这种状态：会话回答 `resource: none`、零次加载和
`frames: null`，从头到尾没有用到任何设备。`render` 那一行是这个进程绘制的第一
帧，所以 1552.92 ms 的时间边界里装的是还冷的设备与渲染器；绘制本身只是 `data` 里
那 77.39 ms 的 `gpu_ms`。`a69f61e1ea53226d` 是套件逐行锁定的帧签名；
`da39a3ee5e6b4b0d` 是 `sha1(b"")[:16]`，即一个前景像素都没有时的哈希；
`max_background_deviation: 1` 则是抖动自身的步长（契约 10.40）。在这一步长下，像
素孪生与模型相差一个字节，800 行中的每一行都仍在坡道上；又因为噪声是对称的，发布
的行均值、端点与 `mean_rgb` 保持不变。那些行已不再是端点字面量：契约 10.38 把一
个像素的颜色定为它背后那条世界射线的海拔，因此会话相机水平指向时，读到的是 [168,
175, 181] 叠在 [65, 82, 98] 之上；(189, 195, 199) 与 (44, 62, 80) 这两个混合常
量，则由天顶与天底的射线达到。

一个完整的会话，附上本次检出的真实回复（data 截断显示）：

```
$ python -m atreeviewer.cli --json-stdio
load cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load", "data": {"backend": "core", "format_version": 5, "path": "cache/selftest/synth/default_lz4.atree", "nodes": 5, "representations": 9, "mesh_representations": 2, "voxel_representations": 7, "instances": 3, "leaf_nodes": 3, "materials": ["MAT_BARK_A", ...], "channels": ["vertex_normal", ...], "load_ms": 6.44}, "ms": 13.02, "err": ""}
select 0 1
{"ok": true, "cmd": "select", "data": {"added": [0, 1], "count": 2, "selected": [0, 1]}, "ms": 0.02, "err": ""}
node draw 0 1
{"ok": true, "cmd": "node", "data": {"action": "draw", "changed": [0, 1], "changed_count": 2, "drawn": [0, 1], "drawn_count": 2, "nodes": 5, "selected": [0, 1], "subtree": false}, "ms": 0.02, "err": ""}
describe 0
{"ok": true, "cmd": "describe", "data": {"target": "node", "node": 0, "representation": 7, "published_representation": 7, "requested": null, "node_summary": {"node": 0, "leaf": false, "voxel_levels": 1, "representations": 1, "voxel_representations": [7], "mesh_representation": null, "representation_labels": [...], "default_representation": {"node": 0, "representation_index": 7, "kind": "voxel", "label": "node 0 voxel LOD 0 (1.0000)", "lod_error": 1.0, "is_voxel": true}, "space": "assembly", ...}, "representation_summary": {"representation_index": 7, "kind": "voxel", "space": "assembly", "owner_node": 0, "voxels": 67, "bricks": 2, "elements": 2, "materials": [0, 1], ...}, "state": {"channel": "vertex_normal", "debug_layers": {"representation_bounds": false, ...}, ...}, ...}, "ms": 0.28, "err": ""}
pick
{"ok": true, "cmd": "pick", "data": {"changed": false, "representation_index": 8, "kind": "voxel", "label": "node 1 voxel LOD 0 (0.8000)", "lod_error": 0.8, "node": 1, "selected": [0, 1], "space": "assembly"}, "ms": 0.08, "err": ""}
channel
{"ok": true, "cmd": "channel", "data": {"all": ["vertex_normal", ...], "available": ["vertex_normal", ...], "catalog": [{"available": true, "code": 0, "group": "vertex", "label": "Normal", "name": "vertex_normal", "reason": "", "voxel_representation": null}, ...], "channel": "vertex_normal", "debug_layers": ["bvh_box", "lod_sphere", "representation_bounds", "mip_label", "selection_hull", "voxel_grid_hint"], "exclusive": true, "vertex_color_modes": ["raw", "semantic"], "voxel_backends": ["hardware", "compute"], "voxel_granularities": ["voxel", "voxel_brick"]}, "ms": 5.81, "err": ""}
render 48 48 frame.png
{"ok": true, "cmd": "render", "data": {"backend": "wgpu", "channel": "vertex_normal", "items": 2, "gpu_ms": 88.68, "ms": 1375.8, "pixels": {"coverage": 0.10981, "signature": "e5f9138c31c19fdb", ...}, "renderer": "ViewerRenderer", "voxel_backend": "hardware", ...}, "ms": 1400.29, "err": ""}
vertex_color semantic
{"ok": true, "cmd": "vertex_color", "data": {"applied": true, "pending": false, "renderer": "ViewerRenderer", "semantic_encoding": "rgb*(0.6,0.6,0.15), blue=stored alpha", "vertex_color": "semantic"}, "ms": 0.24, "err": ""}
voxel_backend compute
{"ok": true, "cmd": "voxel_backend", "data": {"applied": true, "default": "hardware", "offered": ["hardware", "compute"], "pending": false, "renderer": "ViewerRenderer", "voxel_backend": "compute"}, "ms": 21.31, "err": ""}
debug all on
{"ok": true, "cmd": "debug", "data": {"applied": true, "enabled": true, "layers": {"bvh_box": {"applied": true, ...}, ...}, "pending": false, "renderer": "ViewerRenderer", "state": {"bvh_box": true, ...}, "target": "all", "wired": {"selection": true, "source": true}}, "ms": 0.09, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"camera": "atreeviewer.core.camera", "channels": "atreeviewer.render.channels", "materials": "core", "renderer": "wgpu", "resource": "core", ...}, "metrics": {"frames": 1, "last_frame_ms": 88.679, "voxel_backend": "compute", ...}, ...}, "ms": 0.25, "err": ""}
quit
{"ok": true, "cmd": "quit", "data": {"bye": true}, "ms": 0.0, "err": ""}
```

### Requirement coverage map -- 需求覆盖映射

契约 10.21 要的是一张映射，而不是一句声明；第 8 阶段的批准还要求每行旁边配上帧列
和层级列。这些数据存放在 `tests/test_cli_end_to_end.py` 里（`REQUIREMENT_MAP`、
`REQUIREMENT_FRAMES`、`REQUIREMENT_TIERS`、`REQUIREMENT_GAPS`、
`ACCEPTANCE_IN_FLIGHT`），`tests/test_static_rules.py` 负责执行检查。以下任何一
项不一致都会让构建失败：映射里的动词从 `cli/protocol.py` 消失；某行引用的测试不
再存在；某行声称的动词，它引用的测试其实从不发送；某个帧 id 不是
`tools/visual_acceptance.py` 写出的；层级声明与对应用例上的 skip 装饰器对不上；
某行没引用任何在交付层级里运行的用例；某个语法动词无人映射；README 的表行和数据
不一致。下面的表就是由这些数据生成的。

交付的运行（delivered run）就是默认层级：`python tests/selftest.py` 在 50 s 的超
时保护下运行，这个数字是本仓库必须满足的要求。在 `4082ce3` 上，这次运行既没通过
也没跑完 -- 交付的命令跑到 61.45 s 就以退出码 3 停止；跑完的几次分别用了 54.19、
60.85 与 61.55 s，都带 1 个失败；一次带着真实 Qt 窗口跑完的运行用了 78.13 s，带
17 个失败。所以契约 10.94 说的是读数规则，而这句话是文档裁剪之后仅存的记录：上
面那些带日期的实测运行日志，存放它们的文件已在 `56b44a5` 的文档裁剪中删除。
`--quick` 丢掉随包发布的资产；`--full` 把额外层级加回来；摘要会打印默认层级排除
了哪些用例、各自的代价是多少。`tier` 列写明这一行的证明需要哪些运行：`delivered`
表示行里引用的每个用例都在交付层级的自检之内运行；一行若还依赖只有 `--full` 才
运行的用例，就用这些用例的数目来说明这一点，而不是写成已经覆盖的样子。这个单元格
必须是数据，依据正是裁定 10.23：校验代码直接从引用的用例上读装饰器，所以没有喂给
任何门禁的层级声明，一次运行就会被发现对不上。只有当某个在用的测试与一幅真实的帧
至今仍一致，`status` 才写 `proven`； `in flight` 表示这一帧依赖另一位开发者还没
交出的改动；`no frame` 表示这条需求没有可指认的图像，原因见下文。当前代码库里没
有一行是 `in flight`；原本处于这个状态的两行是怎么关闭的，表后那段话有记录。

简报本身没有提交进本仓库，所以一行的措辞若只有一条契约裁定支撑，就在它的 `basis`
字段里写 `INFERRED`，而不是假装引用简报：18 行里有 11 行只依据一条裁定，剩下 7
行是 dev4 给出的最窄解读 -- 只按那个编号，对照实际响应它的 API。

| req | what dev4 reads it to mean | CLI verbs | test that runs it | tier | visual_acceptance frame | status |
|-----|------------------------------|-----------|--------------------|-----------------------|--------------------------|--------|
| 1 | the tool is an application window with docks that opens with no asset loaded | `tab` `layout` `stats` `render` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` | delivered | `01_empty_window` `01_empty_viewport` | proven |
| 2 | the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why | `load` `info` `nodes` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` | delivered | `02_loaded_window` `02_viewport_after_load` | proven |
| 3.1 | geometry is a node tree whose leaves carry representations, mesh representations and voxel representations, in the stored order | `nodes` `representations` `describe` | `RealAssetTest.test_representations_follow_the_stored_order`, `RealAssetTest.test_drawn_real_nodes_render`, `SyntheticSessionTest.test_full_chain` | delivered | `02_hierarchy_outliner` | proven |
| 3.2 | exactly one representation per node is chosen for drawing, and the choice can be changed and cleared | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node`, `RepresentationChoiceSurvivesSelectionTest.test_a_pick_survives_clicking_another_row`, `RepresentationChoiceSurvivesSelectionTest.test_dropping_a_row_from_the_selection_keeps_its_choice` | delivered | `04_representation_list` `04_representation_switched` | proven |
| 4.1 | the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail | `nodes` `describe` `info` | `SyntheticSessionTest.test_full_chain`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` | delivered | `02_hierarchy_outliner` `02b_outline_row_text` | proven |
| 4.2 | drawing is an explicit set the session answers for, and a frame that overflows device memory is stated and survived, not crashed | `select` `node` `render` `stats` | `RealAssetTest.test_drawn_real_nodes_render`, `NodeDrawSetTest.test_nothing_is_drawn_until_the_frame_is_asked_for`, `test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers`, `test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient`, `test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive` | delivered + full (3 cited cases run in --full only) | `03_selection_empty_frame` `03_selection_single_viewport` `03_outline_drawn` | proven |
| 4.3 | the viewport background is the dithered elevation ramp from #bdc3c7 to #2c3e50 mixed per pixel ray and geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient`, `test_render_channels.RenderChannelTest.test_background_gradient_endpoints`, `test_render_channels.EmptyViewportFrameTest.test_the_empty_ramp_is_dithered_and_repeats`, `test_ui_docks.TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize` | delivered | `01_empty_viewport` `01_empty_viewport_gradient_*` | proven |
| 4.4 | frame cost is visible to the user and rendering stops when the view is static; no minimum frame rate is set | `stats` `render` `camera` | `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_frame_surface_reports_measured_numbers`, `ControllerBehaviourTest.test_camera_state_is_composed_from_public_attributes` | delivered | `05_default_channel_hud` `08_idle_stopped` | proven |
| 4.5 | the full debug overlay set exists and every layer changes the drawn frame | `debug` `render` `select` | `NewVerbTest.test_debug_layer_grammar`, `PixelEvidenceTest.test_debug_layers_change_pixels` | delivered | no frame (reason below) | no frame |
| 5.1 | material map sampling reaches the drawn channels, so a bound base colour or normal map changes pixels | `material` `channel` `render` | `NewVerbTest.test_material_maps_round_trip`, `PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels` | delivered | `09_material_editor` `09_materials_window` | proven |
| 5.2 | the visualization channel is switchable, availability follows the asset, and both voxel backends show the same set | `channel` `voxel_backend` `voxel_granularity` `render` | `SyntheticSessionTest.test_channel_availability_follows_the_asset`, `PixelEvidenceTest.test_channels_are_mutually_exclusive`, `PixelEvidenceTest.test_hardware_and_compute_silhouettes_agree`, `NewVerbTest.test_voxel_granularity_switch` | delivered | `06_channel_*` | proven |
| 5.3 | the vertex colour channel can be read raw or as a semantic id | `vertex_color` `channel` `render` | `NewVerbTest.test_vertex_color_modes`, `PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen` | delivered | `06_channel_vertex_color` | proven |
| 5.4 | alpha clip and double sided are user state, 0.333 by default, and 0.0 is a value rather than a sentinel | `material` `render` `select` | `NewVerbTest.test_material_double_sided_switch`, `PixelEvidenceTest.test_alpha_clip_discards_fragments` | delivered | `09_material_editor` | proven |
| 6 | one JSON object per line over stdin and stdout, a documented grammar, and an error reply instead of a traceback | `ping` `help` `quit` `load` `render` `highlight` | `EnvelopeTest.test_ping_and_preload`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `NewVerbTest.test_highlight_verb_is_in_the_grammar`, `GrammarErrorTest.test_each_error_path`, `GrammarErrorTest.test_every_line_this_conversation_wrote_is_strict_json`, `NumberProtocolTest.test_the_envelope_writes_no_number_json_has_no_name_for`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_a_non_finite_camera_argument_and_still_steers`, `test_cli_empty_session.EmptySessionPostureTest.test_a_machine_without_an_adapter_refuses_the_frame_in_one_line`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 7.1 | dependencies, bindings and the asset directory are resolved at run time and reported, never hardcoded | `info` `stats` | `PackageEntryTest.test_info_flag_reports_the_real_backends`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PristineSessionTest.test_stats_reports_the_active_backends` | delivered | no frame (reason below) | no frame |
| 7.2 | large loads stay responsive: an asset can be parsed in the background and awaited without losing the session | `load_async` `wait` `info` `nodes` | `NewVerbTest.test_async_load_and_wait` | delivered | `02_loaded_window` | proven |
| 8.1 | the self test drives the CLI interface for all functionality | `load` `select` `render` `stats` `help` | `PackageEntryTest.test_selftest_flag_forwards_arguments`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 8.2 | nothing is reported green that was not measured on the real asset, and an absent asset is loud | `info` `render` `stats` | `AssetGateTest.test_missing_shipped_assets_are_not_green`, `RealAssetTest.test_drawn_real_nodes_render`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PixelEvidenceTest.test_the_gpu_report_reaches_the_cli` | delivered | `11_saved_render_image` | proven |

有三条需求，CLI 只能部分满足。`REQUIREMENT_GAPS` 逐字存着每一条的理由：

* `1` - the window itself is a ui object; the CLI carries the session and tab state, and the shell itself is covered by GuiLinkageTest.test_offscreen_window_starts_loads_and_closes and by the windowed cases in tests/test_ui_docks.py
* `4.4` - stopping the render loop on an idle view is a ui and render behaviour; the CLI reports measured frame cost and never asserts a frame rate
* `7.1` - Qt binding selection is decided by the ui process; the CLI reports which bindings and backend it resolved

有四行没有自己的验收帧。裁定 10.21 要求给出人工写的理由，不允许留空，所以
`REQUIREMENT_FRAMES` 为每行各存一条，以下就是这些理由的逐字原文：

* `4.5` - the debug overlay has no acceptance step of its own on main: step_channels and step_materials never toggle a layer, so the overlay is proven by tests/test_render_debug.RealAssetOverlayTest pixel diffs and by the CLI debug verb instead
* `6` - the JSON protocol is a pipe with no window, so there is nothing to photograph; the envelope is proven by EnvelopeTest and by the documented demo chain in tests/selftest.py
* `7.1` - which Qt binding won is process state the tool reports in its manifest rather than a frame; the window frames above only exist because the resolved binding drew them
* `8.1` - requirement 8.1 is about the self test itself: its frames are every other row of this table, and its own proof is the suite output plus SyntheticSessionTest.test_documented_acceptance_chain

当前代码库里没有一行是 in flight。`ACCEPTANCE_IN_FLIGHT` 是空的：第 8 阶段还开着
的那两行在第 9 阶段关闭了，这次的关闭有记录可查，不是没有依据的说法。两行的 CLI
那半都落在第 8 阶段。其中
`test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`
在一个不持有资产的会话上，穿过真实的 `--json-stdio` 边界画出 1280x800 的帧，
`EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row` 再逐行测量那张
png。行 `4.3` 依赖的就是同一对，外加
`PixelEvidenceTest.test_background_gradient_and_geometry` 和
`EmptySessionFrameTest.test_the_ui_door_returns_the_same_frame_as_the_verb` --
后者说明视口标签页调用的那个门面方法，会给出与 `render` 动词相同的帧；还有渲染侧
的
`EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient`
。UI 那半落在 `418f9dc` 上：`tests/test_ui_app.py` 在那次提交里终于指认了真实窗
口实际呈现的那一帧。
`TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` 断言一
个未触碰的窗口报告空的 `frame_error`、`frames >= 1`、`presented >= 1`、
`tab.frame_source() == "render_to_target"` 与 `frame["asset"] is None`，然后逐行
读取那道渐变；
`TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` 锁定一组
单值（`empty_word == "presented"`、`empty_debt == "0"`、
`target_settled == "presented"`、`target_unmet == "0"`、
`target_idle_note == NO_ASSET_HINT`、`loaded_asset ==` 资产名），而这条用例此前
断言的是第 8 阶段换掉的无帧姿态。契约 10.24 就是那条裁定：空会话必须说明自身的状
态，在外壳里要这样，在画布上也要这样；10.25 是另一条裁定：归档的基线不得去限制一
个产品本来允许改动的数字。

帧那一侧的依据是实测，不是假设。在当前代码库上跑的
`python tools/visual_acceptance.py --out cache/va_dev4_main`（main `7ab3437`，为
本页运行）就是一次完整的真实窗口捕获，没有用任何 offscreen 标志；摘要在本页按原
文引用，不做转述。步骤 01 以三个尺寸捕获空会话：`01_empty_window` 记下状态栏上的
`no asset loaded - use File > Load atree, or drop an .atree file here`，窗口是
1280x800、dpr 1.75；`01_empty_viewport_gradient_*` 家族按每个尺寸各写一份回读，
通过标签页自己的 `capture_png` 这个入口，而不是去拍一张承载 GPU 表面的控件截图。
把那些 png 读回来，按窗口实际拥有的相机，就得到需求 4.3 的渐变：契约 10.38 按每
个像素自身那条世界射线的海拔取色，所以渐变不再是三条固定的行，而是一张随姿态变化
的映射。工具给一幅捕获的帧评分时，对照的是
`atreeviewer.render.background.expected_bytes`，连同随它一起发布的 `view` 与
`proj` -- 那张映射叠着 10.40 的抖动，也就是像素实际取到的值（在一幅真实的
1280x800 帧上最差 1 LSB，行均值从 [115, 127, 138] 经 [87, 102, 115] 到 [64, 80,
96]，跨度 46.7 个层级）。清单报告
`empty_viewport_gradient.state == "gradient"`，presented/requests 为 1/1、2/2 与
3/3，`waiting_on` 与 `reason` 为空 -- 每个尺寸的帧都不再有未交付的部分，这正是
契约 10.22 对一个空会话的要求。本页早先的叙述 -- 一次 1280x701 的控件抓取、一次
以退出码 6 结束的运行，还有一份归档的 `01_empty_viewport.png`（当时它是均匀的
`#0a0a0a`） -- 说的是第 9 阶段之前的代码库。此后基线已针对渐变帧重新录制，尺寸检
查与内容检查一致，而不是让其中一项把某个修复正要消除的缺陷固定下来；
`--allow-offscreen` 也不再是任何一行的举证方式（已知限制）。像素归档同样重新录制
过：一次运行 `tools/visual_acceptance.py --update-baseline`，在可见桌面上，针对
随包发布的 `Tree_Yoshino_Cherry_01_D.atree`（6 814 485 字节，格式 5，296 个节
点，170 个表示，146 个实例），把 `BASELINE_SUBSET` 指明的全部五个 id 重新归档 --
`01_empty_viewport`、`02_viewport_after_load`、`02_hierarchy_outliner`、
`03_selection_single_viewport` 与 `09_material_editor` -- 按 10.23 的桌面条件，
而不是 `--allow-offscreen` 的那个条件（`tools/pixel_baseline`，提交
`5d81117`）。那五个 id 中有三个不带资产，只在被遮蔽掉的帧时间行里变过；
`09_material_editor.png` 重录后逐字节相同，大纲面板与选择抓取两张则换成了匹配随
包字节的新图。本页引用的 0.000 平均绝对差是契约 10.68 的测量，测的是那个子集当时
包含的四个 id -- 那时停靠分割刚开始被它所属的那次调用取到。当前代码库没有重跑那
次桌面比对，所以替代数字没有日期可标。

那个数字是 10.68 的测量，不属于当前代码库。裁定 10.71 在自己的 **未作论断** 里写
明，它没有重新给归档评分；可它触及的正是那五张截图持有的像素：大纲面板徽标、材质
编辑器的双面标签，和状态行，如今都打印 `rep ?` 或 `not reported`，此前打印的是一
个没人取过的计数（`02_hierarchy_outliner.png`、`09_material_editor.png`）；
`has_color` 现在按颜色流是否存在置位，不再依据 `any(rgb != 0)`；颜色合法地存成黑
色的那些表示，不透明度门禁都会随之改变。在同一次可见桌面的运行重做之前，一份全部
通过的归档只意味着“这些字节匹配的是比当前代码库旧一条裁定的那个代码库”，上面那句
话是历史，不是结果。

`stats` 还带着几何缓存区块，需求 4.2 的断言就来自这些字段：`geometry_uploads`、
`geometry_cache_hits`、`geometry_cache_stale`、`geometry_evictions`、
`geometry_evicted_bytes`、`geometry_cache_entries`、`geometry_live_bytes`、
`geometry_buffer_sets`、`geometry_buffer_shares` 与 `geometry_max_bytes`。`geometry_max_bytes` 是当前生效的字节上限（默认 1 GiB，用
`ATREEVIEWER_GPU_CACHE_BYTES` 修改，`-1` 表示无界），第一帧之前为 `null` -- 缓存
对象要等渲染器第一次上传时才创建，而契约 9.5 禁止在什么都没测到的地方放一个好看
的零。
`geometry_live_bytes` 从 `1325399` 起数的是**设备缓冲集**，不是条目。顶点缓冲存的是
*局部*坐标、实例变换只是每次绘制的 uniform，所以 tier D 的 146 个叶子摆放要的是同一批
字节的 146 份拷贝；共享之后 `geometry_buffer_sets` 记真正 `create_buffer` 出来的套数，
`geometry_buffer_shares` 记从邻居已有的字节上搭过来的那次摆放。同一动作在
`Tree_Yoshino_Cherry_01_D.atree` 上实测 3 套 / 143 次共享、常驻 21956336 字节；我在
`00baef6` 上跑同一棵树同一动作，逐条目记的是 834718572 字节，少 97.4%。
`geometry_uploads` 两种口径下都是 146，因为它数摆放、不数分配，这两件事第一次有了各自
的字段。
同一区块还带着主机侧的打包流记忆（memo）计数：`geometry_payload_packs`、
`geometry_payload_reuses`、`geometry_payload_stale`、`geometry_payload_evictions`、
`geometry_payload_entries`、`geometry_payload_bytes` 与 `geometry_payload_max_bytes`。
需要它们是因为缓存键含变换字节：tier D 的 146 个叶子实例只对应 3 份不同几何，却每次
换入绘制集都未命中，于是重排那些与变换无关的流。这份 memo 与缓存条目同址复用判据，
但独立计 1 GiB 上限，且不改设备侧预算、逐出顺序、条目身份和上面任何一个既有计数。
一次绘制集变更的实测是 2.9–3.3 s 降到 1.18–1.23 s，`pack_vertices` 从 291 次调用变成
0 次。与几何缓存一样，第一帧之前这些字段为 `null`；绘制集没有引入新几何的静止帧，
`geometry_payload_packs` 必须不再增长。
### 等待后台加载

`load` 会一直阻塞到容器解析完成。需要保持窗口响应的驱动程序（或不得超过启动预算
的测试）用这一对异步命令加轮询，全程走的是同一个协议，每行返回一个 JSON 应答：

```
$ python -m atreeviewer.cli --json-stdio
load_async cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load_async", "data": {"backend": "core", "path": "C:/.../default_lz4.atree", "pending": true, "state": "running", "thread": "atreeviewer-load"}, "ms": 6.02, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"loaded": "", "pending_load": {"error": "", "path": "cache/selftest/synth/default_lz4.atree", "running": true, "state": "running"}, ...}, "ms": 0.07, "err": ""}
wait 2
{"ok": true, "cmd": "wait", "data": {"backend": "core", "pending": false, "state": "ready", "waited_ms": 8.11, "format_version": 5, "nodes": 5, "representations": 9, "mesh_representations": 2, "voxel_representations": 7, "channels": ["vertex_normal", "vertex_tangent", "vertex_color", "uv0", "uv1", "uv2", "uv3", "material_id", "base_color", "world_normal", "roughness", "metallic", "specular", "subsurface_color"], ...}, "ms": 8.35, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"loaded": "C:/.../default_lz4.atree", "pending_load": null, ...}, "ms": 0.07, "err": ""}
```

这套做法用文字说明如下：

- `load_async <path>` 从不等待。它的 `data` 是
  `{pending: true, path, backend, state: "running", thread}`，而应答的 `ms` 只
  算*启动*解析花的时间，不算把这次加载跑完的时间。已有异步加载在跑时，工具直接拒
  掉第二个 `load_async`，报
  `an async load of <path> is still running, run 'wait' first`；依赖这次加载的命
  令（`render`、`describe`、去取资源的 `stats`）也一并拒掉，报
  `the async load of <path> is still running, run 'wait' first`。
- 轮询用 `stats`（非阻塞：资源一经接管，`data.pending_load` 就是 `null`，否则是
  `{path, state, error, running}`），或用 `wait <timeout_s>`（最多阻塞指定的秒
  数，然后返回 `load` 本来会返回的同一份载荷，附上 `pending: false`、
  `state: "ready"` 和实测的 `waited_ms`）。
- 每 **25 ms** 轮询一次。测试框架等待时用的就是这个间隔（`tests/harness.py`、
  `wait_idle`），GUI 就绪计时器也是（`atreeviewer/ui/main_window.py`、
  `LOAD_AWAIT_MS`）；所以一个轮询循环只要适合其中一方，就适合三方。轮询更快，换
  来的只是没人计的延迟；更慢又会把总时长推向启动预算。
- 预算耗尽时，应答是一条普通错误，而不是静默超时：`ok: false`，带上
  `err: "the async load of <path> is still running after <timeout_s> s"`；若解析
  自己抛出异常，则带上 `err: "async load failed: <Exception>: <message>"`。两种
  错误都会计入这个会话 `stats` 的 `errors`，待完成的记录也仍能从
  `stats.pending_load` 读到，驱动程序可以自己决定继续等还是放弃。
- GUI 同样转发这些规则：`--width` 与 `--height` 无条件转发给窗口（不设
  `default=None`，因为窗口的默认值在 ui 层，入口点不得重复一遍）；
  `--exit-after MS` 则**只在显式给出时**才转发，所以交互式启动绝不会带上自动退
  出。

<a id="pixel-evidence-on-demand"></a>

### 按需索取像素证据

契约 10.32 接口 3。两个帧入口 -- `render` 动词与视口标签页调用的门面方法 -- 共用
同一个函数体 `HeadlessController.render`
（`atreeviewer/cli/controller.py:4126`），这个函数现在接受 `pixel_evidence`。这
个关键字决定一帧是只*绘制*，还是*绘制并测量*：

| 路径 | 绘制 | 像素回读 | `pixels` 块 | `readback_ms`、`stats_ms` |
|-------|-------|-----------------|----------------|---------------------------|
| `pixel_evidence=True`，默认值：`render` 动词、离屏 png、`tools/visual_acceptance.py`、每一条 CLI 断言 | 1（附加时为 2） | 1 | 存在 | 实测 |
| `pixel_evidence=False`：交互式 pump，等 dev3 定名之后 | 1 | 0 | 缺失 | `null`、`null` |

默认值故意设为 `True`，所以今天任何索取一帧的调用方都不必改变：wire、空会话套
件、VRAM 套件和验收工具仍然收到键完全相同的同一个 `pixels` 块。调用方要退出，就
得显式写出这个关键字，这时应答会带上一条明确的 `"pixel_evidence": false`
（`controller.py:4251`），把它没运行的两个阶段设成 `null` -- 这是契约 9.5 的规
则：没测的阶段绝不包装成零 -- 同时整个 `pixels` 键不复存在
（`controller.py:4266`）。`rendered` 通知照旧剥掉这个块
（`controller.py:4276`），两种情况下事件的形状都不变。
`tests/test_static_rules.py` 里的 `FrameEvidenceGateTest` 是这套做法中“被破坏就
立刻失败”的那一半：应答必须写明自己承诺了哪些证据，拿 `0` 顶替 `false` 就会失
败。

附加路径上，这个入口先绘制画布帧，只有被索取证据时才接着画离屏副本：带证据时
`draws: 2, attached: true, readback submits: 1`，不带时
`draws: 1, readback submits: 0`，因为离屏应答本来就会把附加绘制的那几个数字覆写
掉。这就是 dev2 那条“每一呈现帧一次回读”备注的计数表达。

这个关键字的收益是一组实测 -- 在一个已加载的资源（`default_lz4.atree`，6323
bytes）上、1280x800、经 Vulkan 跑在 NVIDIA GeForce RTX 4060 Laptop GPU 上、六轮
交错；负载见证读数里的那对停顿倍率为 1.01x 与 1.04x，两者都在 1.60 安静区间内
[cache/tmp/p16_probe2.txt]：

| 帧 | 提交 | 回读 | 帧统计 | 总计（中位数） | 最小到最大 |
|-------|--------|----------|------------------|----------------|------------|
| 实测，phase 15 唯一的路径 | 0.16 ms | 1.05 ms | 54.50 ms | 56.03 ms | 54.89 到 58.15 ms |
| 仅绘制，pump 的路径 | 0.23 ms | 无 | 无 | 0.73 ms | 0.70 到 0.98 ms |

视口过去每帧要付出的成本，这个关键字省下了其中的 98.7%（56.03 ms 中的 55.30
ms）；省下的 54.50 ms -- 占 97.3% -- 花在统计遍历，而不是回读本身。GPU 一侧没有
变化：`submit_ms` 就是 `renderer.render()`，两条路径都是 0.14 到 0.25 ms，和
dev2 渲染器备忘录从设备一侧得出的结论相同。这些毫秒是一份报告，不是一道门禁；裁
定 10.32 规定自测只能给结构设门禁，三道结构门禁用的计数来自一个活的探针（未测量
的帧上 `_frame_stats` 调用零次、每帧至多一次回读提交、无证据帧内部没有整帧 numpy
入口点）。十二次蓄意破坏 -- 强行打开回读、声称这个键恒为真、在里面塞一个 `0`、
上报零值的 `readback_ms`、重新测量附加绘制、绘制两次、把一个 `np.median` 内联进
`render()`、把默认值翻成关闭、让 `render` 动词选择退出、为一张 png 重开统计、重
排 `_json_safe`、对未索取的帧运行统计 -- 每一次都在 cache/tmp/p16_negprobe.txt
中按名字使 `FrameEvidenceGateTest` 的至少一条规则报失败；恢复那个文件后这个类重
新全部通过，且已核验那个文件字节完全相同。桩渲染器看到的空会话计数在
cache/tmp/p16_probe.txt。

这个类的第七条规则不是帧门禁：
`test_json_safe_keeps_the_branch_order_the_reply_line_depends_on` 锁定每条应答行
都要过的净化器 -- 收窄类型的顺序不能变、每个容器分支仍然递归、bytes 仍以 `ascii`
加 `replace` 解码，还有说明这个顺序承重的那条 docstring 仍在原处。这条规则锁定
的是形状与注释，不是新行为：这一波没有新增可达的字节来源，这条规则只负责让某种重
排失败 -- 有天会在唯一那条 ASCII 应答行上打印 `b'x'` 的重排，对应的就是那份日志
里的探针 n11。

`pixel_evidence=False` 这条路尚未接线，接线也不归本文件管：
`atreeviewer/ui/facade.py` 与视口标签页属于 dev3，dev3 的 pump 调用写明
`pixel_evidence=False` 之后，实时窗口才拿得到那张表的第二行。在此之前，交互路径
照旧索取证据，付出第一行的代价。UI 保留位图交付路径：视口标签页自己回读帧、自己
blit，呈现出来的画面才能供像素断言与 CLI 截图契约抓取，所以这里省下的是统计遍
历，不是 blit。

### HUD 现在报告什么

`stats.metrics.last_render_ms`、`HeadlessController.last_frame_ms()`
（`atreeviewer/cli/controller.py:5130`）和应答自身的 `ms`，过去共用一个很短的时
钟：基线在 `renderer.render()` 的前一刻起表，后一刻立即停表（`7471529`、
`controller.py:1980`、`1985` 与 `1988`），所以那个数字量到的只是提交这一段的 CPU
实际耗时 -- 热设备上 0.14 到 0.25 ms，与渲染器自报的 `gpu_ms` 吻合到百分之一 --
而 `render_items()`、像素回读和整个统计遍历都落在表外。 `last_render_ms` 随后取
这个值与渲染器数字两者的 `max()`。所以 HUD 显示“0.2 ms”，窗口却挪动如爬行：这个
读数说的是绘制调用，不是整帧。

三者现在承载同一个数字：本控制器产出这一帧的端到端实际耗时，从调用方索取这一帧的
那一刻起表（`controller.py:4162`、`:4222`）。
`tests/test_cli_end_to_end.py:test_frame_surface_reports_measured_numbers`（断言
`:3865`）仍然锁定 `last_frame_ms() == payload["ms"]`，于是 HUD 与 wire 无法各自
漂移；`test_cli_empty_session.py:722` 仍然锁定：帧一经呈现，这个数字就大于零。

这个数字包含：

- `render_items()`：当前选区的可见集合、对应的表示与几何查找，还有每一项携带的变
  换；
- 渲染器的尺寸调整、目标附着/剥离记账，还有 `set_camera`；
- `renderer.render()` 本身，这次调用仍单独拆出 `submit_ms`（本控制器围绕这次调用
  测得的实际耗时，即 `ms` 过去的全部内容）与 `cpu_ms`（渲染器自报的那个数，旧名
  `gpu_ms`，`2e06f70` 起退役），另有 `gpu_wait_ms`（设备侧完成等待）。过去
  测过的那些帧上，前两者相差不超过 0.02 ms -- 这正是要点：一帧的时间不花在绘制上；
- 只有实测帧才做的像素回读（`readback_ms`）与统计遍历（`stats_ms`），两者各自单
  独计时，让读者看出这一帧花在了哪个阶段。

排除在外的是归属，不是疏漏：

- ui 层的 Qt 绘制和位图 blit 都发生在本函数返回*之后*，再加上那次调用做的那次回
  读 -- `atreeviewer/ui/viewport_tab.py` 属于 dev3，呈现帧归它负责；
- 传输层：读命令、组装应答的外层结构、写出 JSON 行
  （`atreeviewer/cli/protocol.py`）。外层结构中的 `ms` 因此是另一张更大的计时
  表，不是帧时钟；
- 窗口服务器在 blit 之后做的任何事。

所以 HUD 的数字是“本控制器产出帧所需的时间”，不是“屏幕每帧显示了什么”。Qt 未经控
制器请求就自行重绘的一帧，永远进不了这张表；本控制器无窗口绘制的一帧，则照样完整
测量。注意 `stats.metrics.last_frame_ms` 与同名的门面方法是两个不同的键：
metrics 字段是渲染器自己的读数，经 `ViewerRenderer.stats()` 从 dev2 一侧带过来，
这就是它跟随 `cpu_ms` 而非 `ms` 的原因；门面的 `last_frame_ms()` 和
`metrics.last_render_ms` 才是控制器的端到端数字。HUD 读数的行格式没变，变的只是
数值；`05` 验收状态仍然断言它非零，而不是断言某个特定的大小。和这里其他每一个数
字一样，帧时间也会附上负载见证读数，读数出自测出它的那次运行。

读本页时要同时记住两个推论。上文引用的那些应答记录，属于它们所描述的那几次运行，
是在计时口径改动之前录下的，所以 `ms` 显示的仍是旧的仅提交宽度，且与 `gpu_ms` 相
等；而在当前代码库上绘制一帧，应答数字会更宽 [cache/tmp/p16_probe2.txt]。另一个
推论涉及 `docs/CONTRACT.md:493`：dev3 第 5 节说叠加层显示 `last_frame_ms`、“它是
围绕提交测得的 CPU 实际耗时” -- 这句话写下时对本控制器还成立，如今已不再成立。改
动这张表的是裁定 10.32，契约这一波不归 dev4 编辑，所以这里把这句话标出来，而不是
悄悄改写基准。

### MSAA 现在报告什么

渲染器需要往解析结果之上再画东西时才画两遍，静帧与回落帧都只有一趟。第一趟是几何 -- 背景、mesh、
voxel、compute resolve -- 画进一张
4 采样的颜色纹理与一张 4 采样的深度-模板纹理，pass 末尾把颜色解析回那张一直在用的单采样
view：离屏是 `_color_view`，窗口是 rendercanvas 交进来的 swapchain view。第二遍在解析之
后开，attach 同一张单采样 view，在里面画选中高亮与 debug overlay。抗锯齿因此属于离屏与
窗口共同的那一段，而不是只属于窗口。为什么必须切成两遍 -- WebGPU 的 `resolve_target` 只
挂在 color attachment 上，深度根本无法 resolve -- 连同被否决的"把 canvas 配成多采样"那条
近路，都记在契约 10.98。

没有开关，一个都没有：采样数固定请求 4，渲染器不公开 setter，也没有环境变量。生效状态有
三个读数 -- `stats()["msaa_requested"]` 恒为 4，`stats()["msaa_samples"]` 是这台设备真正
答应的那一个（4 或 1），两者不等时 `stats()["msaa_fallback"]` 给出原因；同一组事实经
`atreeviewer/render/device.py:describe()` 的 `msaa_requested` / `msaa_samples` /
`msaa_note` 报出。`stats()["gates"]["post_resolves"]` 数的是另一件事：resolve 之后那一遍**真
被开起来并走完了**的帧数，而那一遍只在有东西要往里画（选中高亮且确有选中，或任一 debug 叠加层
亮着）时才开，所以一帧普通的 MSAA 画面与一帧 1x 回落都不推它 -- 它不能用来判"开了没生效"。区
别这两个问题的唯一依据是上面那三个读数（契约 10.98 的 `post_resolves` 那一节点名了这套分工）。
那组键存在的唯一理由，是让"开了没生效"和"真的生效了"在不改代码的前提下读得出区别 -- 10.23
那句"跑不起来的门禁就是红线"说的是同一件事。

代价有两条。一条是显存：按当前尺寸另建两张 4 采样纹理，1920x1080 一档是 63.28 MiB（1280x800
一档 31.25 MiB），而且驻留的不止一对 -- `_msaa_views_for` 为外部递进来的每个尺寸各留一对，
上限 4 条命中即提升，加上主尺寸那对，一个会话最多 5 对（两档尺寸的账、上界的读法，以及"单采样
那对一张也没少、所以没有可减项"这条改口径的理由，都在契约 10.98 的表里）。本机读不到任何设备侧
显存量（wgpu-py 没有这个入口，进程 RSS 227→227 / 229→229 MiB 也印证不了），所以这笔账永久是
算术口径。另一条是拖拽：尺寸每变一档就重建一次这两张纹理，与 `_ensure_targets` 今天对单采样靶
做的那件事同形。本机探针量到一轮"建一张 4x 颜色 + 建一张 4x 深度"中位 0.196 ms（40 次，最小 0.164、
最大 0.355），同尺寸同形状的 1x 一对中位 0.179 ms（40 次）；1280x800 那一档是 0.222 对 0.201 ms --
4x 的建靶只贵一成左右。这一档初稿写的 8.47 对 0.389 ms（21.8 倍）出自一支已经找不到脚本的早期探针，
在合并后的树上复量不出来，已经按契约 10.98 作废。这些都是 `create_texture` 的墙钟，不含
GPU 侧的分配，也不是帧时间。帧时间与回读中位数在渲染器落地之后量到了：1280x800、5 轮各 15 帧，
帧的 CPU 墙钟中位 0.524 ms 对单采样参照 0.504 ms，像素回读 1.296 对 1.129 ms，同一轮里 200 帧
零张新建纹理（条件与散布记在契约 10.98 的实现波次补记第 12 条）。真实窗口的每秒帧数仍然没有一条读数：
本机没有一条不靠人工读 HUD 的采样通路，这一档按 10.94 判成"未测"，剩下的取数阶段按 10.31 的口径回填并注明条件。
还有一条要在验收口径上说明。归因用的是同一棵树上的两臂对照：同一台可见桌面、同一趟
`tools/visual_acceptance.py`，只把 4x 的开关换成让设备探针回答 1x。结果是五张归档帧里有四张在两臂之间
一个像素都没变（`01_empty_viewport`、`02_viewport_after_load` 两张视口帧与 `02_hierarchy_outliner`、
`09_material_editor` 两张面板帧，mean_abs 0.000、最大通道差 0），只有 `03_selection_single_viewport` 变了
1 529 个像素（占该帧 0.088%），因为那一帧把选中节点单独画上画面、才有真正的三角形轮廓。视口那两帧之所以
不动，原因在场景本身：验收画面的视口由 compute 体素解析与叶子 alpha 剪切构成，两者按裁定都留在多采样之外。
至于那三张相对 2026-12-20 存档的红色读数（0.573 / 3.296 / 0.756），它们在 MSAA 之前同机跑出的就是同一组
数字，属于已另案记录的存档过期；抗锯齿在其中的份额只有 `03` 的那 1 529 个像素。几何边确实被 4x 改变，
那是由合成斜面上的边缘判据守住的，不由这五帧证明。基线随后按负责人的点名重录了：在 `3668fef` 的干净树、
同一台可见桌面上跑 `--update-baseline` 写入五张，另起一次会话复验得到 `5 compared, 0 drifted`、五帧
worst channel 全部为 0。被写进基线的改动逐帧归属（两张面板帧归 10.96 记下的列位与编号过期，`03` 归
10.96 与 10.97 的着色层加上 MSAA 这 1 529 px）与前后字节账都记在契约 10.98。

这台设备上还有两条读数值得单独记下，它们决定了 10.98 的形态。第一，`describe()` 的
`features` 是那 61 项 `adapter.features`，里面没有 `multisample` -- 4x 采样不需要申请
任何 feature，这与 10.96 为模板去重量到的 `depth24plus-stencil8` 在这台设备上不需要
feature 是同一条事实的两面，所以这次改动不动应用的 feature 策略。这一段当年还记着同一个
`describe()` 的 `requested_features`（它读回的是 `device.features`）是空列表；自 `8b4bcba`
起那句话不再成立，按 HEAD 重取：本机（Vulkan、NVIDIA GeForce RTX 4070 SUPER、wgpu 0.33.0）
跑不带参数的 `atreeviewer/render/device.py:get_device`，`device.features` 答
`['primitive-index']`，`atreeviewer/render/device.py:preferred_feature_report` 答
`{'asked': ['primitive-index'], 'granted': ['primitive-index'], 'error': ''}`。申请走的是
`wgpu.utils.preconfigure_default_device` 那扇 wish 门，只挂在共享默认设备上，任何点名后端、
功耗档或 `required_features` 的调用仍然只拿到自己给的那份，理由与代价记在契约 10.110。
买下来的是可见性遍的 `draw_indexed`（`49ddd56`），与采样数无关，`multisample` 依旧不在那
61 项里，所以本段为抗锯齿记的 feature 账一字不改，作废的只是应用从不申请 feature 那句
一般说法。第二，以 1920x1080 建纹
理实测 `rgba8unorm`、`bgra8unorm`、`depth24plus-stencil8`、`depth32float` 四种格式，只接受
采样数 1 与 4，2、8、16 一律报 `Sample count N is not supported by format X on this device`
（12 个失败格无一例外）。所以 4 既是本仓库固定的请求，也是这台设备唯一提供的多采样档。

### ARP 现在报告什么

`arp` 是单动词、点分键的旁路开关：`arp` 读整张表，`arp <key>` 读一项，`arp <key> <value>` 写一项，
`arp reset [key|all]` 回到表里声明的默认。面板（`Advanced Render`）只做显示与回读，每一次改动都经
facade 命令进控制器；成功之后 `mark_dirty()`，失败时把控制器当前的值读回控件、把原因写进状态栏。
面板自己不存值，也不写 `QSettings`（`tests/test_advrender_panel.py` 的
`test_no_arp_parameter_is_written_to_the_store` 逐键检查存储）。

面板的存活与它的值都只有一个权威。`advanced_render` 是 `TAB_KINDS` 的第四种，也是窗口自己不建的唯一一种：
它只从 Tabs 菜单的 "New Advanced Render" 一项诞生（`MainWindow._ensure_advanced`），默认不显示；标题栏的
关闭按钮走 `set_tab_visible(False)`，只是把它藏起来，真正卸掉控件的是 `close_tab` → `_release_closed_tab`
→ `AdvancedRenderTab.dispose()`。藏与卸的分别落在持久层：`DockManager` 为它认识的每个面板写 `dock/visible`
与 `dock/order`，所以"建一个再藏起来"不是保守做法，而是把面板留在了下次启动的档案里。重开是一个新面板，
它按会话当时的值起步，不按表里的默认。别处的一次写——`arp` 动词的一行、`arp reset`、还是控制器成员调用——
都由会话的 `arp` 广播送到面板，面板回读之后让行自己变回来，而自己发出去的那次写不会引起第二次回读
（`tests/test_advrender_panel.py` 的 `TestThePanelFollowsTheSession` 逐条钉住，含 `close_tab` 之后订阅为空）。
`snapshot()["advanced_render"]` 报 `created`、`visible`、`dirty`、`state` 四项，其中 `created` 是"从来没建过"
与"建过又藏了"唯一的分别。

`tests/test_advrender_cli.py` 与 `tests/test_advrender_panel.py` 把这句话变成机器检查：面板、控制器、CLI 动词、
渲染器四条腿对 50 个键逐一取值再取值（`TestFourWayAgreement`），被拒绝的取值要让四条腿一起留在原处、让控件
回到控制器报的那个数（`test_a_refused_value_rolls_the_row_back_and_moves_nothing` 与
`test_a_refused_verb_line_leaves_all_four_legs_alone`），而 `stats()["arp"]["changed"]` 只许
点名真正离开默认的那几行。

面板上最常出现的"没生效"不是缺陷，而是行与行的从属：`params.ARP_GATES` 记下每一行等的是哪个开关
（50 个键里 49 个有上游，只有 `enable` 自己不等别人），`params.gate_reason` 把这张图写成一句人话，
`AdvancedRenderTab._refresh_gates` 在每次回读之后把当前状态下动不了的行标出来——名字列变暗、每个控件的
tooltip 用那句话起头、同一句还写进无障碍描述和那一行的 `arpInert` 属性、点一下名字列就经
`focus_gate` 滚到并聚焦那个父键。一个原因只写在它所解释的那一行上：行的下面不再排任何成段说明，
`INERT_NOTES` 的两段、`enable` 关掉时那条 `arpGateNote` 汇总与拧开后的 `arpQuietNote` 都已经从
`advanced_render.py` 删净——是删掉而不是缩写，整板惰性那句话的归属是渲染层自己的
`fidelity_notes()["arp"]` 与本文；探针在活的 docked 面板上实测 0 个可见散文 QLabel，这是
CONTRACT.md 10.113 第一节的规矩。tooltip 的后半句取的是
`ArpParam.hint` 而不是 `ArpParam.description`：`row_sentence` 只读 `hint`，没有 `hint` 的行退回自己的
label，因为 50 条出货描述里 47 条超过 `params.HINT_LIMIT` 的 80 字符（最长的一条 2817），照着它切的
只会是半句没说完的话。门禁句与行句都要上过屏时由 `arp_strings.compose_tip` 合成——两段各自都合规
不等于并起来合规，装不下的那半句是整句丢掉而不是留下一个断尾。
只把 `enable` 拧开、其余留在表里声明的默认，标出来的有 10 行：`ground.color`、`ground.size`、`ground.offset`、
`ground.shadow`、`ground.ao`、`shadow.blocker`、`shadow.vsm_min_variance`、`shadow.vsm_max_variance`、
`shadow.vsm_blur`、`smaa.threshold`；按真正出货的默认（`enable` 自己关着）则是 49 行，除 `enable` 以外的
每一行都在等它。最后那行是反向的——SMAA 只在 TAA 关掉时才被编码，所以 `enable` 一开它就暗着。

标出来而不是禁掉，是那条规矩的另一半：一个灰到点不动、原因又藏在点不动的东西后面的控件，比一个还活着、
说自己等什么开关的控件更糟。行保持可编辑，于是一整套状态可以在父开关打开之前先排好，会话两边都照收；
标记每次都由表重算，翻一个父键它的子行就一起亮回来。`tests/test_advrender_panel.py` 用 AST 扫这个文件，
钉住它一次 `setEnabled` 都没有调用；`tests/test_advrender_params.py` 的 `GateTableTest` 钉住这张图本身，
包括每个被引用的键都真实存在、每个 mode 门写的取值都在该键的候选里。

这一轮重排只动面板的形制，不动上面那套读法：分组标题是一排可折叠的组头（`arp_sections.SectionHeader`），
右侧标着这一折会拿走几行，字取自 `params.GROUP_TITLES`，前三组各成一节、其余各节折在 "Render Settings"
之下，构成节与子节的层级；建板时全部展开，折叠态记在进程级的 `advanced_render._FOLD_MEMORY` 里，关掉
标签页再打开会按关掉时的样子重建，但它不进 `QSettings`——会话才是取值的权威，折叠只是视图。名字列排的
是短标签（`params.LABEL_LIMIT` 22 字符封顶：`Enable Advanced Render Pipeline` 排成 `Enable Advanced Render`、
`Ground Receives Shadow` 排成 `Ground Shadow`、`Shadow Map Resolution` 排成 `Resolution`）；滑杆是方块状的
主题色控件——8×14 的 `accent` 把手立在 2px 的槽线上，四角半径为零；滚轮经过它时不动它，因为出货的滑杆是 `advanced_render._ARPSlider`，覆写 `wheelEvent` 对事件调 `ignore()`（10.53），把这一格交还给外层滚动区。折叠只是不显示，
不是不生效——收起的节里的行照样跟随会话的回读。

四处报告回答四个不同的问题：

| 位置 | 回答 | 关键字段 |
| --- | --- | --- |
| `stats()["arp"]` | 这台渲染器有没有在跑旁路、跑了多久 | `enabled`、`asked`、`active`、`reason`、`samples`、`frames`、`changed`、`convergence_frames`、`convergence_target`、`accumulating`、`accumulated_frames`、`last_frame_ms`、`last_encode_ms`、`last_gpu_wait_ms`、`timing`、`stages`、`notes`，另有一帧报过之后才挂上的 `pipeline` |
| `stats()["arp"]["stages"]` | 每一遍自己量到了什么，没跑的那遍为什么没跑 | `reported`，加按 pass 槽取名的每遍块：`dfao.boxes_*` 是盒表普查（`rows`、`boxed`、`duplicates`、`distinct`、`kept`、`dropped`），`shadow.shadow_bias_*` 是把 `shadow.bias` 换算成贴图纹素的读数（`shadow_bias_texels` 是打包的深度项，`shadow_bias_compare_texels` 是同一份深度项在正对光与掠射两端的比较宽度，`shadow_bias_texel_budget` 是本阶段认为合适的 1..3 区间，`shadow_bias_unit` 与 `shadow_bias_sized_by` 说的是法线偏移量的参照物），`shadow.shadow_blur*` 是把
`shadow.vsm_blur` 对照模糊核 0.5 纹素下限的读数；共用一个阶段对象的几个槽各自报同一份读数（AO 一遍占 `dfao`/`gtao`/`contact`，post 一遍占 `composite`/`taa`/`smaa`/`tonemap`）；`visibility` 那个槽由一个 `StagePair` 占着，它把两个阶段对象各自摊进 `members`，索引化的计数器与 `primitive_index` 就在 `members["arp-visibility"]` 里，读法见下文 |
| `stats()["arp"]["pipeline"]` | 这一帧真的走了哪几遍，没走的那遍为什么 | `enabled`、`timing`、`frames`、`route`、`produced`、`passes[name].{registered,in_route,encoded,contributed,cpu_ms,cpu_ms_total,encodes,skips,failures,last_reason}`、`displayable`、`defect`、`core`、`cpu_ms`、`cpu_ms_total`、`convergence_frames`、`convergence_frames_needed`、`accumulating`、`history_frames`、`history_valid`、`extent`、`resets`、`history_clears`、`cache_drops`、`last_reset.{reasons,caches}`、`notes`、`targets`、`stages` |
| `fidelity_notes()["arp"]`，同一条 Lane 也在 `stats()["arp"]["notes"]` | 哪些出货开关这一帧失了效，以及为什么 | 单行 ASCII 句子列表；ARP 从未跑过一帧时整条 Lane 是 `null` |

`stages` 与 `notes` 都挂在 `stats()["arp"]` 下面，是因为"我改了开关，画面为什么没动"只有一个入口：
拿得到 `stats` 的调用方不一定拿得到 `fidelity_notes`，更不一定愿意为一次诊断去自己建渲染器。转发只有
渲染器到自己 `stats()` 的那一跳，与 `stats()["geometry"]` 同一条形状，控制器不加自己的测量；`stats`
动词的回答因此也带 `data.arp` 这块，`pipeline` 仍只在渲染器给出之后出现。通道按帧报表的对象身份缓存，
只在下一帧换掉报表时重建，ARP 关掉的那条路一次都不建它，所以取数变富不等于帧变慢。
`pipeline["stages"]` 是原始报表，里面可能挂着渲染器持有的实时句柄，所以不上线；上线的是洗过的浅通道，
只留严格 JSON 装得下的字段，装不下的按 key 整条丢掉而不是留一个没人能断言的 repr。`encoded` 与 `contributed` 是两个数，是因为
"这一遍被编进帧里"和"这一遍真的放了纹素"不是一件事：一个自己把自己摁住的阶段同时是已编码和空，
只看前者读不出区别（`pipeline.py:852`，计数来自 `_tally_contribution` `:494`）。

可见性那一遍还多答一个问题：这一帧它是用哪条臂画的。出货形态在 `arp_mesh.wgsl` 里把每个
盒子摊成 36 个顶点、每行发一次 `draw`，着色器要的 `primitive id` 只能从 `vertex_index / 3u`
推；索引化形态在 `atreeviewer/render/shaders/arp_mesh_indexed.wgsl` 里改发 `draw_indexed`，
`primitive id` 直接取自 `@builtin(primitive_index)`，一个盒子因此只占它的 8 条顶点记录
（`atreeviewer/render/voxel.py:VERTS_PER_VOXEL` 是 8，
`atreeviewer/render/voxel.py:INDICES_PER_VOXEL` 是 36；
`atreeviewer/render/advrender/raster.py:VERTEX_RECORD_BYTES` 把合并流按 128 字节一条记录绑成
顶点缓冲，正是那个比例赖以成立的绑法）。第二个着色器文件不是排版选择，两条边界都在本机量过
（同一块 NVIDIA GeForce RTX 4070 SUPER、wgpu 0.33.0，直接 `create_shader_module` 加
`create_render_pipeline`）：`@builtin(primitive_index)` 放在 `fs_indexed` 那种 fragment 位置上
编得过，放在 vertex 入口上，即使设备带着那一项、模块带着那条 enable，也照样报
`Built-in PrimitiveIndex is not available at this stage`；反过来，`enable primitive_index;` 在
没有 `primitive-index` 的设备上是解析期就被拒、整个模块出不来（`unsupported enable-extension`），
所以它进不了 `arp_mesh.wgsl`——那文件里还编译着出货入口。`49ddd56` 因此单独开了这一遍入口，
`atreeviewer/render/advrender/raster.py:ArpVisibilityStage.INDEXED_INCLUDES` 是空元组，装配链只有
`arp_abi.wgsl` 加本体，那条前缀由 `atreeviewer/render/advrender/raster.py:PRIMITIVE_INDEX_ENABLE`
在装配好的文本最前面补上。自 `8b4bcba` 起出货的共享设备带着 `primitive-index`，这条臂不再是
死码。两处读数因此互斥：走索引化时报 `index_slots`、`primitives`、`vertex_records`、
`indexed_pipelines` 与 `primitive_index` 而不报 `vertex_slots`，退回出货形态时反过来，分岔的两头
是 `atreeviewer/render/advrender/raster.py:ArpVisibilityStage._ensure_indexed` 与
`atreeviewer/render/advrender/raster.py:ArpVisibilityStage._disable_indexed`，后者还会把一句以
`indexed visibility disabled` 开头的 note 写进 ARP 的 notes。本机一次 `node draw all` 加
`material autoload` 加 `camera fit` 的 tier D 会话，用出货 CLI 跑 `render 560 420`
（`python -m atreeviewer.cli --json-stdio`，一条命令一行回），那一帧的
`stats()["arp"]["stages"]["visibility"]["members"]["arp-visibility"]` 报 `frames` 为 1、
`draws` 为 592、`primitive_index` 为 1、`indexed_pipelines` 为 3、`pipelines` 仍是 3、
`index_slots` 为 27 552 867、`primitives` 为 9 184 289（恰为 `index_slots` 的三分之一）、
`vertex_records` 为 24 964 043，没有 `vertex_slots`，notes 里没有一条提到 indexed 被跳过；
同一份阶段对象换到不带这一项的设备上报 `vertex_slots`，那几个索引化键整条缺席。退路不是猜的：
`tests/test_advrender_visibility.py:ArpVisibilityIndexedTest` 在无 GPU 的替身设备上把两条臂的
计数器与 op 序列逐行钉住，`tests/test_advrender_device_features.py:PreferredFeatureDoorTest`
钉住那扇门只在共享那一侧开。

`vis.cells` 的剔除带来一种要预先说破的差别：剔除开着与关着，网格臂逐字节相同，体素臂不是
零差——差的是 depth32float 平局的方向翻转，不是剔除的损害：同深度的碎片由绘制顺序裁决，
顺序换了、赢的那个跟着换（fill 0.80 差 74 字节/29 纹素、最大 104 LSB；fill 0.98 差 35/15、
最大 58；TAA 关掉的惰性见证也差 21/7、最大 155）。对照全部干净：coverage 五位小数一致，
subject-mask XOR ≤2 纹素（2.2e-6，比 0.05 的上限低四个数量级），material-range 开关两侧同为
0.95865，任何一处都没有掉盒的签名。这条按画面完整性接受——平局两边在深度上分不出胜负，
可见性本来就是构造替人裁决的。

`arp` 动词的 JSON 回答第五个问题：当前值、默认值与被改过的那几项 —— `state`、`values`、`keys`、
`applied`、`pending`、`renderer`、`availability`、`reason`，裸读另带 `defaults` 与 `groups`，点名某个
键时另带 `key`、`text` 与 `param`。先下发再记录（10.73），所以被拒绝的值不会改写表。

两处刻意的"没生效"是有名字的，不必读代码：TAA 关掉之后 SMAA 接手，`route` 里 `smaa` 顶掉 `taa`；
GTAO 与 DFAO 都关掉之后合成遍整段跳过，而不是跑出一个中性值。第三种最容易被当成 bug —— 旁路建不起来
时会一次性记下原因并退回出货路径，`stats()["arp"]["reason"]` 与 `availability["gaps"]` 说的就是那一句。
编译被拒是第四种：装好的某一遍的 WGSL 在自己的设备上编译不过时，那一遍当场自锁，两次
reset 之间不再重试，帧按它缺席的形状出；一次 reset（ARP 关→开、参数或资产变更、resize——
凡是 `pipeline.RESET_ACTIONS` 落到阶段上的那次调用，相机推挤不算）把编译门重新打开一次，
阶段报表里的 `compile_refusals` 自此累计、跨 reset 不清零。
在 `stages` 里，注册了却一帧没编的那一遍答 `{"reported": false, "encodes": 0, "reason": ...}`，不会把
构造函数的零当成测量；ARP 关掉，或者会话还没有渲染器，`stats` 的这一块都是同一个回答：
`{"stages": {"reported": false}, "notes": null}`。空会话里 `None` 与空列表的分工沿用 10.71。

还有一类"没生效"既不来自开关，也不来自缺陷，而来自取值落在模型读不到的区间里，这一类现在自己报出来。
`contact.min_distance` 的起点被 `arp_ao.wgsl` 压在行军距离的一半上（`contact.length 0.14` 时上限就是
0.07），所以 `arp contact.min_distance 0.1500 clamped to 0.0700: contact.length 0.1400 caps the march
start at half the march distance` 会出现在 notes 里，而 0.01 与 0.07 保持安静；同一份画面在 0.07 与 0.15
之间逐字节不动（480,000 纹素里动了 0 个），0.01 则动 5,942 个，都在树冠内侧的缝隙上。`shadow.vsm_blur`
从前在静止场景里根本到不了画面——半径只在 `paint()` 里被记下，而命中复用键的 `encode()` 不会走到那儿——
现在它进了复用键（只有 vsm 进，pcf/pcss 一个像素都不多花），并且 0.1..0.4 这一段会被核的下限抹平，
于是那一行会说"At shadow.resolution 1024 the row cannot soften an edge until it reaches 0.5"。
`dfao.resolution` 与它们不同，是一条曾经真死了、后来被修活的行：体积一直按它重建、也确实被采样，第一次触碰
落在 `0.15 * range_w`，余量取 `max(field, span_open - Δt)`，但命中权重从前取 `reach * (k² + n²) / (k² + t²)`，
而这条链最早的一跳就停在 `t == near`，分子分母相等，体素恰好在树冠定遮挡的地方被自己约掉了——所以旧读数是
32/64/128 逐字节相同，买到的是重建的开销而不是画面的差别。修的是两处，一处在权重、一处在体积：分子现在取
`max(voxel, near)²`、体素留在分母（`arp_ao.wgsl:879-887`），而 `max(k, n)² <= k² + n²` 保证同一 `dfao.range`
下不会有任何一跳比以前更黑；体积以前随 `dfao.range` 胀缩，`arp_ao_tap_weight` 的体素于是和可达距离同源，锚点
自己把自己抵消掉，现在体积就是场景盒本身，体素只随 `dfao.resolution` 动。三档的触碰锚点因此是
`0.553885 / 0.749788 / 0.822517`，`tests/test_advrender_ao.py` 的
`test_the_contact_tap_itself_is_worth_different_at_different_resolutions` 按小数钉住这三档（上一组
`0.483231 / 0.639394 / 0.785331` 是体积还跟着 range 胀缩时的读数，只能当历史值引用）。干净前导上重测：tier D
三个档位差 4.6719% 的纹素（`tests/test_advrender_panel.py:1011`、`:1319`），所以这行是活的，面板的
`SWALLOWED_ROWS` 因此空着（`advanced_render.py:488`）；另一组读法（tier D、560x560、每臂十六帧的时间均值）是
出货栈里 res 64 对 res 32 动 16,349 个纹素、关掉 GTAO 动 16,748 个，res 128 分别动 16,862 与 17,351 个。旧正文
那组 32/64/128 的像素差是在累积帧上读的，不能当现值引用。它买到的一直是重建的开销，但现在这份开销买得到画面。
`ground.size` 同理有个随相机走的天花板：`arp_ground.wgsl` 先丢掉超出 `depth_range.y` 的命中再做落影测试，拟合视角下 16→24 与
24→40 都动不了一个纹素。<!-- TODO(arp-ui): 面板重排已把上文的 `SWALLOWED_ROWS` 行号引用校正到 `advanced_render.py:488`，再重排还会挪位；本段同时假定"每行的活/静"这一层随重排保留、只是不再写成行下方的整板汇总，若 arp-ui-rules 整个撤掉静默车道则这半句要跟着改 -->

盒表里的一个框说的是几何住在哪，不是说框里的空间是实的。`sources._hull_fill` 量一个 draw 的三角形铺开
的面积（体素行量的是格子的外露面）占它自己 AABB 外壳的多少，DFAO 按这个比例给命中加权，于是 `arp_ao.wgsl` 里一次触碰的答案是
`hit = open_fill * arp_ao_tap_weight(t, voxel, range_w, lift)`（`:1004`）：`open_fill` 管"这个盒到底填了多少"，
`arp_ao_tap_weight` 管"这一跳离得有多近、场能分辨多细"，等于 `clamp(reach * max(voxel, near)² / (voxel² + t²), 0, 1)`
且 `reach = max(1 - t/range_w, 0)`（`:879-887`）。填充率只减命中的分量，射程照旧——下一段说的就是这件事。
一棵稀疏的花树不再把自己的包围盒当成一整块挡板印在地上。
两条臂都量，且都按面积量：网格行累加它真的画出的三角形面积，体素行累加它画出的格子的**外露面**
（`sources._voxel_hull_fill`，六格面减去相邻格共享的面）除以同一层外壳——体素表示的解码记录没有索引缓冲
可走，而外露面正是同一个形体被三角化之后的表面积。体素行从前按构造答 1.0，理由是"盒就是被画出来的那些
格子的外壳"；那是把外壳的*尺寸*当成了外壳的内容，出货资产里这些格子只填满它所界定体积的 0.24% 到 0.60%，
146 个互相重叠的实心盒正是把树冠压黑的原因。改完之后出货资产的体素填充率是 0.40 到 0.55，网格那三个叶子
表示是 0.27 到 0.38（此前文档里"枝条约 0.05、花瓣喷雾约 0.1"是编的，已按实测替换）；体积分数不是可用的替代，
它小一个数量级，而着色器每盒只读一个浮点。格点检查不过、格子数超过 `sources.FILL_CELL_LIMIT` 的行同样退回 1.0。
填充率走盒行低角的 `.w` 备用通道，步长与偏移都没动，所以这不是 ABI 变更；量不到几何的盒按闭盒（1.0）
回答，夹具里那些实心盒子因此量到与改动前逐位相同的算术。加权只减命中的分量，不动射程：盒子到达的距离
仍是 `dfao.range`，因为把 march 的步长下限也按比例缩小，射线会跳过它刚刚肯信的这层薄壳。比例同时进
盒表的签名，同一批盒子换了几何就重建视场；一份几何超过 `sources.FILL_SAMPLE_LIMIT` 个三角形时按等间隔
抽样量——它是着色权重，不是有人复核的测量。

`cs_gtao` 只靠深度估半球可见性，分不清"遮挡物"和"我站着的那张面"：出货资产的花冠是一团 alpha
剪出来的花瓣片，深度从一个像素到下一个能抖好几个纹素，于是每一片花瓣都在给自己上遮罩。改前量到的
形状是 97.7% 的切片都记到命中、命中平均落在行程的 0.843 处（本该近处先赢），体内均值 0.7483、
34.2% 的体内纹素低于 0.70、3x3 盒模糊解释不了 78.7% 的方差--那是脏，不是缝里的影。第一版修复把
起步整个挪到半径的四分之一（`ARP_GTAO_MARCH_START = 0.25`），同一取景（700x700，拟合到 0.85，
8 帧）脏确实没了：体内均值 0.8295、低于 0.70 的 19.4%、高频份额 0.737；但这一步同时扔掉了近场，
而 post 夹具那两只分开的盒子结构全在行程的前四分之一里，起步一挪过 0.075 与 0.10 之间，复合积就
跌破它的空间信号下限（斜率项为零时 0.075 量到 0.030826 还绿，0.10 量到 0.029652 已红，旧形状 0.25
量到 0.023064；下限 0.030215）。出货形状因此改成两段式：起步只让过第一半步
（`ARP_GTAO_MARCH_START = 0.05`，那里的投影还落在查询纹素自己的脚印里），自遮挡改在逐样本处
拒——一个遮挡物沿切平面走出 `lateral` 远，得比切平面高出 `0.1` 纹素加 `ARP_GTAO_SLOPE = 0.5` 乘
`lateral` 才肯记。深度读进的法线误差锥随行程变宽，浅平的视高角在任何真实距离上都是表面自己的
噪声；真正的缝壁以陡角立起，处处活下来。这与阴影偏置的斜率项同一个形状。同一取景量到体内均值
0.7994、低于 0.70 的 26.7%、高频份额 0.754、标准差 0.1813：三种形状里结构最多（旧形状 0.1495、
起步归零不拒 0.1713），亮面比不拒的干净（0.7994 对 0.7423），道比旧形状多一线脏（0.754 对 0.737），
换来的是 post 夹具 0.030660 的绿——复合积的空间信号现在是构造出来的，不再靠"把近场扔掉"这件
运气。把斜率项单独拆开量（起步 0.05 但斜率为零）高频份额回到 0.767、体内均值掉到 0.7625，可见脏
是斜率项杀的，不是那半步。开关本身仍响：`gtao.enable` 对它关掉时体内动 13.6955 LSB，99.80% 的
体内纹素都动了（`cache/probe/ao_field.py`，PNG 与裁图同目录）。`tools/arp_visual_check.py`
的 lever 列在 700x700/fill 0.95 读到 5.7794 LSB，默认 1280x720 拟合视角读到 1.78--同一个效应，
差别全在剪影：coverage 0.3056 对 0.1130，整幅均值把一个只在缝里出现的东西除掉了八成背景。所以面板
把 `gtao.enable` 列为活键没有说谎，那条"活/惰性"的质疑读的是统计而不是画面。但"亮面上不再落灰"这句
只在两体解析夹具上成立（`test_gtao_darkens_the_crevice_and_leaves_the_open_floor_clear`：离盒十纹素的
地板读回整 1.0000）；出货花冠上没有那样的地板，下一段按验收取景把它真正买到的份额量了出来。

那条 break 也换了。它原先按下一步的衰减 `1 - step / radius` 收工，前提是一个触碰沿切平面不会比它
走过的距离更近；这前提不成立--`lateral` 是到"march 落点那个纹素上的面"的平面内距离，一面往前倾的墙
会在行程很晚处被找到，却站在离查询点很近的平面位置上，于是后面的一步能记到比前面算出的上限更大的
衰减，被截掉的那条切片其实还在往上走。现在只按 `scale_cap` 收，那是每一项剩余触碰都真被它封住的数。
单帧的 GTAO 道仍是抖动图（16 条切片各带一个随机旋转，摊平靠时域历史），所以车道 PNG 与画面 PNG
长得两样，这是有意的。

三个开关各自单独打开、对"ARP 开而三条遮罩全关"的那一帧作差，验收取景（1280x720、拟合到 0.80、
`taa.jitter 0`、40 帧预热、探针 `cache/probe/dev2/pic3.py` 与 `pic4.py`，量于本波形状改动之后，
PNG 与数字同目录）读出来是这样：体内均值 108.609 的花冠，`gtao` 一条压掉 7.3235 LSB 并动 92.74%
的体内纹素，`contact` 一条压掉 3.1423 而只动 35.72%，`dfao` 一条压掉 9.8030 并动 99.59%，三条一起
（出货态）压掉 14.3491。缝能不能被指出来要看花团之间那条窄缝带与开阔花瓣面的亮度差怎么变：GTAO
把这条差拉开 0.8361 LSB，接触阴影拉开 0.6639，DFAO 反过来压窄 1.2725，出货态净拉开 0.1138--旧
形状上是净压窄 0.1957，出货画面里的缝现在是能指认的。GTAO 赢的份额也涨了：缝差占它总压暗量的
11.4%（0.8361 对 7.3235），旧形状是百分之八。把 `gtao.radius` 从 0.12 抬到 0.25 与 0.50，灰与缝
一起涨（压暗 8.3480 与 9.1499 对 7.3235，缝差 1.0083 与 1.2344 对 0.8361）--旧形状上"抬半径只买
灰不买缝"（7.1914 与 7.8715 对 0.4408 与 0.4783）的理由在这形状上不再成立，默认留在 0.12 只是因为
动它要动参数表，不在这次修改的边界里，抬不抬留给表的主人。裁图里能指认的也是同一件事：`gtao`
单独开时花团之间的暗带确实比开阔面沉，`dfao` 单独开时是亮面被抹得更平，两条都开（出货态）花团
之间的缝仍比开阔面沉，不再像旧形状那样整棵树被调平。

DFAO 在这一取景还是平的，而这一波把"为什么平"量到了底：它不是方差小，是它没有可变的自由度。体积是
每个 draw 的世界 AABB 的并（`cs_dfao_build` 逐格写 `arp_ao_box_distance`），alpha 剪出来的花瓣片进
体积只是一块板，花瓣轮廓根本不在里面。插进道里的探针读回：被记的命中 100% 落在 `t == lift`（那一跳
自己的 `t / range_w` 从 p25 到 p99 都是 0.1499），三分之一的射线是探针已经站在别人的盒子里记上的，
其余是从距首探针不到一个 `step_floor` 的盒壳上记的--核里那条距离衰减一次也没被走到，道剩下的唯一
变化是盒表的填充率。体内 0.7582 / 标准差 0.0549 对 GTAO 的 0.7994 / 0.1813；而 0.7582 = 1 - 0.3225 x
0.7498，那个 0.3225 正落在这批叶子表示公布的 0.27..0.38 填充带里。这条算术钉在
`tests/test_advrender_ao.py` 的 `TestDfaoTapKernelCPU.test_one_first_tap_outranks_every_tap_the_march_could_still_take`：
res 64 出货默认下第一跳记 0.7497881，后面八跳全加起来只有 0.5018393--一跳顶得上一条射线余生的总和，
且网格越细这个比越低（res 32 是 0.828，res 128 是 0.625）。参数表里 `dfao.enable` 曾写着 "the term
darkens contacts instead of the whole picture"，这一句被上面的读数直接推翻，已删；`min = p01 = p10 =
0.7158` 是上一波在 700x700 上记下的读数、本波未复核，但它与本波量到的机理一致。

这条缺口（D6）在这一波被正面试过一次，然后退回，记录在此免得下一个人重走：让一条从别人盒子里起步的
射线跳到那个盒子的出口再记（新增 `arp_ao_box_exit`，命中不再钉死在 lift）。实测把道底从 0.7582 抬到
0.8400、把 `min(gtao, dfao)` 里 DFAO 的绑定份额从 71.91% 降到 54.53%，但缝-面差更坏了（车道单位
+0.0136 到 +0.0334），两体夹具的遮罩被压平（`ratio.std` 0.00276，低于 `tests/test_advrender_ao_shading.py`
要求的 0.005 下限），而且它会让一个真被关在闭合盒里的接收点读成全亮。三样都不可接受，改动已回退，
退回时 `arp_ao.wgsl` 与 D6 试验前逐字节相同（本波随后又改了 GTAO 的起步与自遮挡斜率，见上段，
那不属于 D6）。剩下能动这条缺口的只有合成：验收取景下、本波形状改后
重测，`min(gtao, dfao)` 让 DFAO 在 64.85% 的体内纹素上成为绑定项（缝带 59.19%、开阔面 69.90%），
剪掉的是 GTAO 已有深度的 50%（0.1003 对它自己的 0.1996）；把 DFAO 从链上摘掉、只留 `gtao * contact`，
同一取景压暗 9.8466 LSB 而把缝-面差拉开 1.1829 LSB--比三条全开更像"缝里更暗"。这条账连同数字写进
`cache/handoff/dev5.md`；
`arp_post.wgsl` 不在这一波的文件范围里，所以这里只交账、不动它。时间一律未测：这张卡上同时有六七个
道在跑。

一帧与下一帧的差别只剩两条通道，裁定者是 `ids.temporal_sampling`，调用点只有一处（`renderer._arp_context`，
它喂的是相机块，`ArpFrameContext.frame_index` 仍是真计数器）：
`ArpCamera.jitter.xy` 被 `abi._shear_rows` 折进 `view_proj`，整幅投影因此每次渲染平移不超过一个纹素，
`jitter.z` 是帧序号，`cs_gtao` 与 `cs_dfao_sample` 拿它当 `arp_r1` 的旋转种子。这两样都只有时域遍能把它们
摊平，所以路由里没有 TAA 的一帧答 `(0, 0)` 与索引 0：同一份不改的配置连续两次渲染逐字节相同（改之前
tier D 樱桃在 700x700 上动 17.6% 的纹素，只把剪切归零仍剩 4.9%，那剩下的就是两个 `arp_r1`），`view_proj`
退回 `proj * view` 的乘积。冻的是采样**相位**，不是帧内容——每个靶照样每次重建，动灯、动开关、动相机都
改画面，`tests/test_advrender_determinism.py` 把两侧同时钉住，`taa.enable` 为真时序列一字不动，出货默认
那张画因此没有变化。那一档要的东西是可复现而不是静止：同一次冷跑的第 N 帧在两次运行里必须同字节。两条
副产品写在这里免得被当成 bug——没有时域遍时 `taa.jitter` 是惰性键，动它画面不动；AO 的每帧旋转也停了，
`gtao.samples` 调低时看到的是固定图案而不是待平均的噪声。`arp_abi.wgsl` 里 `ArpCamera` 的头部写着哪几条
通道允许逐帧变、由谁裁定。

收敛是另一件事，而且 `stats()["arp"]["convergence_frames"]` 报的是一把倒计时：还想要几帧，不是已经攒下
几帧样本。同一个零有两种互不相干的来路——历史满了，或者这条路由里根本没有时域遍——把它对着
`convergence_target` 念出来，一幅还在晃的画面就成了"0 of 32，已收敛"。分开这两件事的是紧挨着它的两个键：
`accumulating` 答这一帧到底有没有时域遍（读自管线的同名键），`accumulated_frames` 才是历史里真攒下的帧数，
`taa.enable` 关掉时它们答 `false` 与 `0`，视口因此一帧空闲泵也不多挂。泵本身照旧：
`convergence_frames_needed` 报几帧，`ViewportTab` 就把空闲泵多挂几帧，上限
`ARP_CONVERGENCE_ASKS` 次后交还给普通空闲停止；到点停止与收敛完成都会在
`arp_convergence_state()["note"]` 留一行话，离屏回读也等到报 0 才下载像素
（`tests/test_advrender_seam.py` 的 `ArpReadbackConvergenceTest`）。ARP 的靶始终是单采样
（`stats()["arp"]["samples"]`），出货可视化的 4x 仍只由 `render/device.msaa_sample_count()`
一处决定。

绘制表的缓存键是 `_content_revision`，不是 `_scene_revision`，这两个计数器差的就是相机：
`pack_frame_uniform` 把 `view` 写在 0..15、`proj` 写在 16..31、`eye` 写在 32..35，所以
`FRAME_CAMERA_LANES = 36` 就是那条分界，`_frame_content_signature` 从这条泳道往后取块签名；
`_scene_revision` 仍取整块的答案，因为时域规则要靠它看见一次推挤，历史才重得来。`sources.plan`
与 `sources.draw_signature` 读的是绘制列表与参数表，从不读相机，从前却拿那个含相机的计数器当它们的
缓存键，于是拖拽的每一帧都在重新规划一份自己刚刚建好、逐字节相同的绘制表：tier D 樱桃在 1280x720
上，轨道中的每一帧要 81 个 bind group、7 个 buffer、1 张 texture，静置的帧只要 17/0/0，而同一趟改动
把轨道帧的宿主时间从 38.6 ms 降到 11.4 ms、把 18 帧拖拽从 18 次重建变成 18 次复用。
`tests/test_advrender_seam.py` 的 `SceneRevisionGuardTest` 钉住另一半：显式 bump（改灯、改 mip、
改通道、改绘制集、改材质、动地面开关）一处不少地仍然同时动两个计数器。静置的一帧仍在
`tools/gpu_frame_time.py` 那条 5 ms 之下，负责人自测的读数是 `19b48bf` 上网格臂 1.668 ms（640x360）
与 2.071 ms（1280x720）、体素 LOD0 3.562 与 3.900 ms，`cac079f` 之后在一张空闲的卡上（利用率 11%、
SM 时钟 2520 MHz）重取体素 LOD0 1280x720，得中位 3.983 ms、同轮最小 3.872、最大 4.737 ms。轨道那一
帧仍然在这条线之上，这里有意不给它写数字：那个中位数要等一次串行的复测重新认定之后才落到本页。
多出来的是重置的代价，而这个代价现在算两件事：`_sync_state` 按"那张缓存到底读了什么"给每个作废原因定性
（`pipeline.py:137` 的 `RESET_ACTIONS`），六个名字里只有 `camera revision` 买不到丢缓存。一次推挤照样清时域历史
——累积图的纹素是跟着视图走的——但没有任何阶段被叫去 `reset`：阴影图、bind group、DFAO 体积都留在原处，
`ShadowStage.encode` 的复用键第一项就是 `cache_revision_of(ctx)`（`shadow.py:1477`，取内容计数而不是场景计数），
轨道帧走的是命中分支——`_draw_calls_last` 归零、`shadow_reused` 加一（`:1490-1491`、`:1753`）——只重算那个本来
不进键的 `shadow.bias` 块。报表把两个动作分开计数（`history_clears` 与 `cache_drops`，`pipeline.py:889-890`），
并留下最后一帧看到的两串原因（`last_reset`，`:894-895`）：一帧在 `cache_drops` 里就必然也在 `history_clears`
里，反之不成立——这正是这一拆要能被看见的形状。轨道那一帧省下多少毫秒仍然欠着：拆分进树之后没有一次在空闲卡上
的复测落到本页，所以这里有意不给轨道帧写数字。

视口长大曾经让画面的一整圈根本没被画过，这条留在这里是因为它的一般规律比缺陷本身值钱。ARP 开着，
把视口从 640x360 拉到 1280x720，tier D 第二格约 1.6% 的纹素是 `RGBA(0,0,0,0)`，形状正是树自己的
轮廓，连续三帧以上原样留着：文件里读到的是黑，而把 alpha 叠在白底上的聊天看图窗口把它显示成白。
管线是看见这次重设尺寸的——`AdvRenderPipeline._sync_state` 从持有者读出新的 extent、记下 "resize"、
逐段 `reset`，`ArpTargetPool` 也交出一整组新的 1280x720 靶；没跟上的是 post 那一遍：它的 TAA 历史对
是从上一位持有者那里借来的，借来的东西仍留着旧的 extent，而 `cs_taa` 与 `fs_tone` 由新的相机块驱动，
屏幕泳道给出的纹素坐标夹到新 extent。放大因此留下一圈从没被写过的环，缩小不留——借来的大纹理照样
盖得住小画面；`textureLoad` 也不做边界检查，越界答 `vec4(0)`，那正是透明黑，而天空由 `fs_tone_bg`
程序化画出，所以脏的只有树。修法是认领而不是记住：`_drop_borrowed_views` 解绑借来的 view 而不销毁
原物，resize 分支与 `reset()` 都走它，`_ensure_history_views` 按对象身份重新认领，不再"见着就返回"
（`tests/test_advrender_post.py` 的 `TestArpPostExtent` 逐条钉住重设之后每个绑定都取新 extent）。
留在本页的规律是：从别的持有者那里借来的一条 view 仍然是按尺寸定身份的状态，"我已经绑了个东西"
不等于"我绑对了那个东西"。ARP 关掉时出货路径全程逐字节相同，像素基线也一动没动
（`5 compared, 0 drifted`）。

相册里"收敛把画面压暗"那条，按今天的样子要反过来读：定下来的那一帧比第一帧更亮也更准。
第一帧在均值上是显示忠实的（对真值的全幅偏差 ≤0.05、冠层 ≤0.3 LSB），收敛帧逐纹素更准
（对真值的平均绝对差 1.41 对 3.44），却带一份共享的正偏置（全幅 +0.71、冠层 +5.76 LSB，有
符号）；冠层均值在头 7 帧里从 100.35 走到 106.26，第 7 对起逐位锁死，真实的失效会把这一步
重放一遍。机理在编码顺序而不在历史设计：线性 rgba16float 累积、整帧只编码一次，与逐样本
编码相比，sRGB 复合 tone 的凹性把这份偏置留在收敛侧。那条"条纹"照片还系于它被拍下的那棵
树：它拍在 task-arp3b 落树之前的树上，那棵树的可观测是净空天加永久翻搅，出货树的可观测是
冻结后的逐位锁定，arp5b 的 F1 再把 540 纹素的边缘条纹摘掉——换一棵树、换一个失效节奏，
条纹的可见度跟着变，那张照片不跨树复现。

相册那条"出货与 ARP 的色调劈分"在 DFAO 活过来之后更宽了：四张姿态上 DFAO-on 又把体内压暗
2.8 到 9.6 LSB（avg8 有符号：P1 -3.42、P2 -7.34、P3 -9.57、P4 -2.83），暗下去的是体内与缝里，
剪影、轮缘与空洞照旧，天空整片为零，也没有添任何新的斑点、斑块、网格或光晕。同一次量里
DFAO-on 让 97-99.5% 的体内纹素动了 4.3-10.3 LSB——旧相册"DFAO 眼睛看不见"的判定描述的是
死掉的构造，活过来的 DFAO 在验收取景下肉眼可辨。劈分变宽是接受的已知差，不是合并阻塞项。

强边缘两个纹素以内最多 +12 LSB 的提亮是 TAA 历史夹持（history clamp）的交互，不是新道：
98.9-100% 的提亮纹素都落在边缘 2 纹素带内，形状贴着轮廓走。良性，记录在此。

参数表是 50 个键，下面这张就是全部，次序取 `params.ARP_PARAMS` 的声明顺序，也就是面板里
`params.ARP_GROUPS` 那 10 个分组的次序；逐键的长说明在 `arp <key>` 回答的 `param.description` 里
（逐字发出，最长的一条是 `vis.cells` 的 2817 字符），面板每行 tooltip 的后半句取的是同一个 `ArpParam`
上的短句 `hint`（上限 80 字符），两份文字都只在 `params.py` 写一次，面板不自己造句子。这张表只钉类型、
默认与合法取值，写的是 `params.format_value` 的形式，也就是存储里的那个小写 token：面板的 mode 组合框把
候选显示成大写缩写（`pcf` → `PCF`、`pcss` → `PCSS`、`vsm` → `VSM`、`aces` → `ACES`、`filmic` → `Filmic`、
`none` → `None`、`reinhard` → `Reinhard`），count 的候选原样显示成十进制数字（`512`、`1024`、`2048`、`4096`），
存的与答的仍是下面那一列的小写。
`dfao.range` 的读数响应不是单调的：0.03 / 0.25 / 0.5 / 1.0
四档上道均值 0.784 / 0.843 / 0.788 / 0.775、冠层最暗纹素 0.710 / 0.786 / 0.735 / 0.714（tier D
樱桃、480x480、DFAO 单道、样本钉死），中段偏低是因为加宽的地板从近处的触碰那里拿走权威，快过
加宽的窗口用命中补回来——量法与机理都记在该键的 `param.description` 里（`arp dfao.range` 的回答）。
越界是拒绝而不是夹紧，`count` 与 `mode` 只接受候选之一，
`color` 要三个 0..1 的分量，`direction` 要三个非全零的有限数（归一化发生在打包那一步），
布尔认 `true/1/on/yes` 与 `false/0/off/no`。十个布尔里 8 个默认为真，其中 5 个是 `*.enable`
（`shadow`、`contact`、`gtao`、`dfao`、`taa`），`vis.cells` 也默认开（盒子剔除，见上），默认关着的两个是 `enable` 与 `ground.enable`。
`arp reset <键>` 回到这一列的默认，空着的 `arp reset`、`all`、`*` 回到整张表；把 `enable` 那列复位会把会话开关一起放掉。取值那一列是机器比对项（`tests/test_static_rules.py:3010-3017` 与 `tests/test_advrender_params.py:ReadmeTableTest` 都拿它比 `params.format_value` / `row.choices`），在 `format_value` 仍答小写之前不要把这里的大写缩写搬进表里。

| 键 | 类型 | 默认 | 取值 |
| --- | --- | --- | --- |
| `enable` | bool | false | true \| false |
| `ground.enable` | bool | false | true \| false |
| `ground.color` | color | 0.42, 0.42, 0.44 | 三个 0..1 分量 |
| `ground.size` | float | 6.0 | 1.0..128.0，步长 0.5 |
| `ground.offset` | float | 0.002 | 0.0..0.05，步长 0.0005 |
| `ground.shadow` | bool | true | true \| false |
| `ground.ao` | bool | true | true \| false |
| `light.dir` | direction | 0.466, 0.744, 0.478 | 非零三元组 |
| `light.intensity` | float | 2.4 | 0.0..8.0，步长 0.05 |
| `light.color` | color | 0.82, 0.82, 0.78 | 三个 0..1 分量 |
| `light.ambient` | color | 0.28, 0.28, 0.3 | 三个 0..1 分量 |
| `light.ambient_intensity` | float | 4.0 | 0.0..16.0，步长 0.05 |
| `shadow.enable` | bool | true | true \| false |
| `shadow.resolution` | count | 2048 | 512 / 1024 / 2048 / 4096 |
| `shadow.mode` | mode | pcf | pcf / pcss / vsm |
| `shadow.samples` | count | 16 | 4 / 8 / 16 / 32 |
| `shadow.radius` | float | 3.0 | 0.0..8.0，步长 0.1 |
| `shadow.bias` | float | 0.04 | 0.0..0.5，步长 0.005 |
| `shadow.normal_bias` | float | 0.02 | 0.0..0.2，步长 0.005 |
| `shadow.blocker` | float | 1.0 | 0.5..4.0，步长 0.1 |
| `shadow.vsm_min_variance` | float | 0.002 | 0.0..0.1，步长 0.0005 |
| `shadow.vsm_max_variance` | float | 0.25 | 0.0..1.0，步长 0.01 |
| `shadow.vsm_blur` | float | 2.0 | 0.0..32.0，步长 0.1 |
| `shadow.extent` | float | 1.2 | 0.5..4.0，步长 0.05 |
| `contact.enable` | bool | true | true \| false |
| `contact.steps` | count | 16 | 4 / 8 / 16 / 24 / 32 / 48 |
| `contact.length` | float | 0.14 | 0.0..1.0，步长 0.005 |
| `contact.thickness` | float | 0.03 | 0.0..0.5，步长 0.002 |
| `contact.power` | float | 2.5 | 0.25..8.0，步长 0.1 |
| `contact.min_distance` | float | 0.01 | 0.0..0.2，步长 0.002 |
| `gtao.enable` | bool | true | true \| false |
| `gtao.radius` | float | 0.12 | 0.0..1.0，步长 0.005 |
| `gtao.samples` | count | 16 | 4 / 8 / 16 / 32 |
| `gtao.scale` | float | 1.0 | 0.0..4.0，步长 0.05 |
| `gtao.power` | float | 1.0 | 0.25..4.0，步长 0.05 |
| `dfao.enable` | bool | true | true \| false |
| `dfao.resolution` | count | 64 | 32 / 64 / 128 |
| `dfao.range` | float | 0.5 | 0.0..4.0，步长 0.01 |
| `dfao.steps` | count | 6 | 2 / 4 / 6 / 8 / 12 / 16 |
| `dfao.power` | float | 1.0 | 0.25..4.0，步长 0.05 |
| `taa.enable` | bool | true | true \| false |
| `taa.history` | float | 0.85 | 0.0..0.98，步长 0.01 |
| `taa.clamp` | float | 0.35 | 0.05..2.0，步长 0.05 |
| `taa.jitter` | float | 1.0 | 0.0..2.0，步长 0.05 |
| `smaa.threshold` | float | 0.08 | 0.0..1.0，步长 0.005 |
| `tone.exposure` | float | 1.0 | 0.0..8.0，步长 0.05 |
| `tone.operator` | mode | aces | aces / filmic / none / reinhard |
| `tone.white` | float | 1.0 | 0.05..8.0，步长 0.05 |
| `tone.contrast` | float | 1.0 | 0.0..2.0，步长 0.01 |
| `vis.cells` | bool | true | true \| false |

## 自测

```
python -m tests.selftest [--suite NAME] [--budget SECONDS] [--full] [--quick]
                         [--refresh] [--no-demo] [--quiet] [--list] [--assets-check]
                         [--json PATH]
```

一条命令跑完全部内容：合成资产生成、容器格式套件、跨进程 CLI 套件、仓库静态检
查、检出的同级套件，还有端到端 JSON 演示。输出包括逐项计时表、逐套件汇总、子系统
表（默认路径实际选用哪个成员）、每个归属方还缺的契约成员、阻塞断言清单；另附一个
总计，对照契约 10.8 默认的 50 秒预算（硬上限 60 s，`--budget` 只能上调超时阈
值），还有一个档位块，说明本次没测哪些用例。在第一个用例上方，运行还会打印这些秒
数是在什么机器条件下测得的 -- 契约 10.30 的起始负载见证读数 -- 并在最后一个套件
之后打印契约 10.31 要求的第二个读数，标注为 `(when the run ended)` 或
`(when the guard stopped the run)`，再配一条配对行，说明机器是保持原状、变忙还是
变闲；档位块在每个记档数字旁重复这两个读数，两侧都没测到的运行则不记录档位，并说
明缺的是哪一侧。`--full` 默认自带 120 s 超时阈值，因为它跑的是交付档位省掉的用
例，而不是同一批用例跑得更慢。

退出码：

| 退出码 | 含义 |
|------|---------|
| 0 | 全部通过，且确实读到了随包资产 |
| 1 | 有项目失败或报错 |
| 2 | 测试框架或命令行本身出错 |
| 3 | 超出实际耗时预算 |
| 4 | 没有随包资产的证据：某个档位缺失，或有读取它的用例跳过了 |

之所以设退出码 4，是因为一次从未打开真实资产的运行，能证明的东西远少于真正打开过
的运行；而 `assets/yoshino_cherry_01` 没有检出时，CLI 会退化到仅合成的档位：没有
这条规则，那次运行就会直接报通过。这道门禁读两样东西，都取自本次运行本身：一是
A、B、C 与 D 四个档位是否就在解析出的资产目录下的磁盘上，二是有没有项目跳过，且
附注了某个资产缺失或被抑制。消失的都是真实资产那一组的断言：`RealAssetTest` （通
道可用性、档位计数、stats、材质、像素）、`FallbackParityTest`（真实容器上与独立
判定基准的一致性）、`GuiLinkageTest`（跑在资产 D 上的实时离屏窗口，读取器、工作
线程与画布拆除这几条路径都在这里走一遍）、`test_render_debug` 的
`RealAssetOverlayTest`，还有 `test_ui_app` 的 `TestRealAssetLaunch`（一直跑到退
役前）。要接受这些用例缺席并保持全部通过，唯一的办法是 `--quick`（或
`ATREEVIEWER_SKIP_ASSETS=1`），运行会明确说出这一点。`--assets-check` 只打印这个
判定并返回对应退出码；`tests/test_cli_end_to_end.AssetGateTest` 里的反向测试，正
是在 `ATREEVIEWER_ASSETS` 为空的情况下驱动它。

退出码 4 是一道双保险式的门禁，不是资产缺失时的常见表现：
`AssetGateTest.test_missing_shipped_assets_are_not_green` 在
`ATREEVIEWER_ASSETS` 为空的情况下运行
`python tests/selftest.py --assets-check`，就能得到它。正常完整运行时，资产断言
会先失败或报错，运行以 1 退出，所以只有套件全部通过、缺的又正好是资产证据时，才
会看到 4。

实测的起点是 dev/4 `40514a5`，快进到 main `9f178e9`，带着契约 10.30 的负载见证读
数（`4a5ee27`）与契约 10.31 的见证读数对和 cli 裁剪；运行环境是 CPython
3.13.11、经 Vulkan 的 NVIDIA RTX 4060 Laptop GPU 与离屏 Qt，四个随包资产都在场。
**交付的运行就是默认调用**：契约 10.16 签核的才是这组数字，另外两个档位只是同一
个套件去掉或增加用例，绝不是同一批用例跑得更弱。下文每个秒数都连同产生它时的机器
条件一起给出，取自那次运行打印的见证读数对，因此无需重跑任何东西，就能区分机器忙
造成的慢数字与档位本身的慢数字；小节 [负载见证读数](#the-load-witness) 说明这个
数字是什么、又不能说明什么。

| 调用 | 项目数 | 实际耗时 | 测得这些秒数时的机器条件 |
|------------|-------|------------|-------------------------------------------|
| `python -m tests.selftest`（交付版，phase 16 wave A） | 806 通过，7 跳过（0 阻塞），0 失败，0 报错 | 41.60 s，退出码 0，在 45 s 预算之内，就是本页逐套件表与 wave A 各段引用的那条 `2026-11-30T17:57:02Z` 记录。wave A worktree 上取了四次默认档位运行，另一次是在同一个代码库里把基线控制器与静态规则恢复原样之后取得的；phase 15 报告之下的那段把五次全部列为实测，而非平均 [cache/tmp/p16_tier1.txt] [cache/tmp/p16_tier_after1.txt] [cache/tmp/p16_tier_after2.txt] [cache/tmp/p16_tier_final.txt] [cache/tmp/p16_tier_before1.txt] | 四次交付版代码库运行的配对，起始 -> 结束：**41.60 s 处于 1.04x -> 1.52x**、41.23 s 处于 1.03x -> 1.34x、43.15 s 处于 1.07x -> 1.57x、41.85 s 处于 1.90x -> 1.34x -- 最后一次的起始样本高于 1.60 安静区间的上限，它记录的是一台在运行期间逐渐变闲的机器，这正是引用 41.60 s 那一对的原因。A/B 里改动前的一侧在同一桌面上用 `7471529` 控制器测得 42.38 s，处于 1.04x -> 1.37x。五次的起始读数都在区间内，没有一次撞上超时阈值；桌面上除了团队自己的工具调用之外没有别的重负载 |
| `python -m tests.selftest`（交付版，phase 15） | 786 通过，7 跳过（0 阻塞），0 失败，0 报错 | 41.26 s，退出码 0，在 45 s 预算之内，就是 phase 15 那一页引用的那条 `2026-11-30T16:40:41Z` 记录，它已被上一行取代为历史；那一页取了十次默认档位运行，并把十次全部按实测报告，而非平均。这一行取代掉的 phase 14 记录是 775 通过 / 0 失败 / 0 报错 / 7 跳过，42.80 s 出自六次运行（两次完成于 41.73 与 42.80 s，三次停在 45.26、45.86 与 46.46 s，另有一次放宽到 `--budget 180` 的探测完成于 156.40 s，带 3 失败与 1 报错，这四例都是 `test_cli_end_to_end` 中的子进程开销用例）；那份记录每次运行只取一个见证读数，还少十一个用例，所以仍是历史，不是这一行的数字。契约 10.29 记下的是引入见证读数之前那个代码库上的四次安静运行，用时 37.07 到 39.02 s，契约 10.30 记下负责人在负载下对它的一次运行用时 45.77 s | 这一行描述的那些运行打印的配对，起始 -> 结束：**41.26 s 处于 1.19x -> 1.02x**、41.42 s 处于 1.07x -> 1.03x、42.52 s 处于 1.08x -> 1.76x、43.56 s 处于 1.03x -> 1.02x、43.74 s 处于 1.04x -> 1.03x，外加 46.39 s 那次拦下处于 1.32x -> 1.67x。每个起始读数都在 1.60 安静区间内（1.03x 到 1.32x）；四个结束读数与各自的起始一致（1.02x 到 1.03x），另有两次在安静的起始之后越过了区间上限 -- 一次来自完成运行的 1.76x，一次来自撞上超时阈值的 1.67x。phase 14 在 [负载见证读数](#the-load-witness) 一节留下的缺口，正是靠运行自身的输出补上的，而不是靠某个机器负载模型。之前那个代码库上的四次运行，起始测得 1.03x、1.04x、1.19x 与 1.41x；那份代码不取结束样本，所以完全没记录结束读数。桌面与 phase 14 相同，团队自己的工具调用在跑，没有别的重负载；契约 10.30 用六个竞争进程测到的 1.75x 与用十六个竞争进程测到的 6.22x 探测，连同本阶段偶然抓到的 51.03x/58.55x 读数，一起留在这一小节作负载参考点 |
| `python -m tests.selftest --quick` | 768 通过，13 跳过（0 阻塞），0 失败，0 报错 | 记录到 33.07 s，退出码 0，在 45 s 预算之内，就是 `2026-11-30T16:41:55Z` 那一行。这一档本来就不加载随包资产，运行也这么说明 -- 一次没有选择跳过资产的运行遇到这种缺失，正归退出码 4 管 | 起始 1.45x，结束 1.06x，两者都在 1.60 安静区间内，中位数 1.809/1.915 ms，与上面的运行同一桌面 |
| `python -m tests.selftest --full` | 793 通过，0 跳过（0 阻塞），0 失败，0 报错 | 记录到 62.95 s，退出码 0，在 120 s 预算之内，就是 `2026-11-30T16:43:01Z` 那一行 | 起始 1.51x，结束 1.02x，两者都在 1.60 安静区间内，中位数 1.776/1.748 ms，同一桌面 |

phase 15 那一批为本页取了十次默认档位运行，十次全部按实测报告，而非平均。交付版
代码库上的六次是 41.26、41.42、42.52、43.56 与 43.74 s，每次都打印 786 通过 / 0
失败 / 0 报错 / 7 跳过（0 阻塞），并以 0 退出；另有一次 46.39 s 的运行停在 45 s
超时阈值上，打印 `the budget was exceeded, this run fails`，带
`tiers: default not recorded`，以 3 退出，且没有任何用例失败。本分支就是从
`9f178e9` 这个提交切出来的；这个代码库上的四次 -- cli 裁剪之前的那一侧，用同一个
驱动与同一套随包的超时阈值取得 -- 有两次完成于 44.23 与 45.00 s（775 通过，退出
码 0），两次停在 45.36 与 47.29 s（退出码 3；45.36 s 那次在预算耗尽前测完了全部
775 个用例）。十次运行中没有任何用例失败或报错。那一批的表格引用的记档运行是
41.26 s 那次，它的记录表时间戳是 `2026-11-30T16:40:41Z`；wave A 代码库的记录表里
`default` 条目是 `2026-11-30T17:57:02Z` 那次运行，本页逐套件表引用的正是这条记
录。记录表在批次之间的先后顺序值得说一句，因为它正是下面那个块记录的机制：一次超
时拦下会把档位从记录表里丢掉，所以 46.39 s 那次拦下打印了
`default  unmeasured (no recorded run of this tier in .../tier_ledger.json)`，直
到 41.42 s 那次运行写回一条记录，而最后写入者获胜 -- 之前那个代码库上的两次运行
在两个批次之间各自记下自己的 44.23 与 45.00 s 行，交付版代码库里最后完成的那次运
行，就是这个文件现在保存的内容。dev4 的本地记录表是本阶段重建的，不是沿用下来
的，所以其中每一行都出自本阶段。用例数相对本页上次记录的 775 有变动，是因为 dev4
为契约 10.31 新增了十一个用例：`tests/test_cli_end_to_end.py` 里多出的两个
`LoadWitnessTest` 用例（现为九个）、`tests/test_static_rules.py` 里多出的五条
`LoadWitnessWiringTest` 规则（十条），外加一个带四条规则的
`Phase15CostRuleTest`。这十一个用例的实测成本是负的：见证读数类用例的耗时从之前
代码库上七个用例的 495.5、530.1 与 543.2 ms，降到交付版代码库上九个用例的
145.0、149.3、153.5、156.2 与 158.9 ms（记档那次为 153.5 ms），因为它现在在
`setUpClass` 里对机器采样两次，而不是每个用例各采一次。九条新静态规则在记档那次
运行中花掉 52.6 ms 用例时间，这仍在同一套件于之前那个代码库上本来就有的波动范围
内（之前是 472.9、473.9 与 555.3 ms 的套件计时，这里是 416.1、423.5、559.1、
583.1 与 636.5 ms），所以本页不声称静态套件有任何节省：静态组在五次完成的交付运
行中测得 2.54 到 3.09 s，而它的配额是 3 s；它在 43.74 s 那次运行中超出（3.09
s），就像之前那个代码库上 44.23 s 那次运行超出到 3.40 s 一样。下面按小节逐条列出
各项裁剪，并对照各自的计时。

Phase 16 wave A 在本分支上又取了五次默认档位的运行，报告照旧用实测值、不做平均。
四次来自交付版代码库：41.23 s（配对 1.03x -> 1.34x）、41.85 s（1.90x ->
1.34x）、43.15 s（1.07x -> 1.57x），外加记档的 41.60 s（1.04x -> 1.52x）。41.85
s 那次是唯一一次起始样本高出安静区间的，它报的秒数对应的是一台在运行途中逐渐变闲
的机器。每一次都打印 `806 pass, 0 fail, 0 error, 7 skip (0 blocked)` 并以 0 退
出，没有一次撞上超时阈值 [cache/tmp/p16_tier1.txt]
[cache/tmp/p16_tier_after1.txt] [cache/tmp/p16_tier_after2.txt]
[cache/tmp/p16_tier_final.txt]。第五次是 A/B：同一个代码库，把
`atreeviewer/cli/controller.py` 与 `tests/test_static_rules.py` 重新检出回
`7471529`，在 1.04x -> 1.37x 下打印
`799 pass, 0 fail, 0 error, 7 skip in 42.38s` [cache/tmp/p16_tier_before1.txt]。
于是用例数在本页上从 786 -> 799 -> 806 变动，两级增长都能归因：多出的十三个来自
dev1 的 `test_core_format`（129 到 139）和 dev3 的 `test_ui_app`（75 到 78），都
是合并后的基线 `7471529` 带进来的；另外七个是 `FrameEvidenceGateTest`。这七个在
A/B 两侧之间只多花 5 ms 套件计时（566 ms 对 571 ms，46 条规则对 53 条），差值就
在本段已为该套件报过的波动范围内，所以本页不声称任何一侧存在静态成本。wave A 真
正改变秒数的地方是 [按需索取像素证据 ](#pixel-evidence-on-demand)，不是档位：四
次交付运行横跨 41.23 到 43.15 s，基线运行是 42.38 s，这个跨度正是 phase 15 那批
五次完成运行本来就出现过的同一波动范围。

这一轮计时没有复现契约 10.29 在安静机器上测到的数字，本页只陈述条件、不与之争
辩：交付版代码库上五次完成的运行，起始读数都在 1.03x 到 1.19x，处在 1.60 安静区
间之内，桌面上是团队自己的工具调用在跑。有一次运行撞上超时阈值，而那次拦下正是契
约 10.31 要解决的情况 -- 完整输出如下，取自 `cache/tmp/p15_tier_after2.txt`：

```
  load witness (at the start of the run, before the first case) 1.32x stall (cpu ratio 0.93x, 40 bursts of 20000 iters, median 2.122 ms worst 2.811 ms, wall 87.1 ms against cpu 93.8 ms) -- inside the 1.60 quiet band
  BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 46.39s of the 45s budget
  load witness (when the guard stopped the run) 1.67x stall (cpu ratio 1.11x, 40 bursts of 20000 iters, median 1.981 ms worst 3.311 ms, wall 86.4 ms against cpu 78.1 ms) -- above the 1.60 quiet band, this run's seconds describe a loaded machine
  load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall, 40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end sample was above it, so this machine got busier while the run was going
  the budget was exceeded, this run fails

  tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier
    raise the guard with --budget 105 or run the narrower tier
    load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall, 40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end sample was above it, so this machine got busier while the run was going
```

同一次运行如果放在 phase 14 的代码库上，除了它自己那次拦下，能多出的只有一句
`1.04x stall -- inside the 1.60 quiet band`，两处说法的矛盾就这样留着没人解释 --
而契约 10.30 正是把这个发现作为实测极限记下来的。之前那个代码库上的四次运行里也
有两次撞上超时阈值：47.29 s 那次停在起始读数 `1.19x stall` 上；45.36 s 那次停在
`1.03x stall` 上 -- 它把全部 775 个用例都测完了，预算是在最后一个套件之后才用完
的。两次都没打印结束样本，因为那份代码不取结束样本。被拦下的后果始终一致：退出码
3、不记录档位、`TOTAL 4 pass` -- 一次超时拦下会丢掉 `run_suites` 的逐套件结果，
只剩四行 `steps` 进了项目表，这正是上面 phase 13 记录解释过的同一行为。契约
10.30 的负载参考点仍然写在当初测出它们的地方：一是 1.75x 下的 45.86 s 拦下，取自
dev4 的一次探测 -- 那次探测启动了六个存活时间短的 CPU 竞争进程，随后又把它们结
束掉（
`load witness 1.75x stall (cpu ratio 0.93x, 40 bursts of 20000 iters, median 1.728 ms worst 3.022 ms, wall 72.4 ms against cpu 78.1 ms) -- above the 1.60 quiet band, this run's seconds describe a loaded machine`
，超时阈值在 `test_ui_app` 中触发）；二是 6.22x 下带着十六个竞争进程的 156.40 s
运行，那一次有四个子进程用例没有通过
（`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` 因 18 s 的
`subprocess.TimeoutExpired` 超时、
`GuiLinkageTest.test_exit_after_bounds_the_live_shell` 与
`GuiLinkageTest.test_present_application_shell_starts_and_closes` 卡在同一个子窗
口上，还有 `RealAssetTest.test_drawn_real_nodes_render` 在帧开销断言
`14878.22 not less than 8000.0` 上失败）；三是 45.26 s（1.07x）与 46.46 s
（1.04x）两次机器安静、却只有单个样本的拦下 -- 本阶段补上的那个发现正是由它们引
出的。那四份日志属于 phase 14，都不带结束样本，凡引用处都照此标注。把计时关卡归
到竞争属性名下的那份契约是 10.28，而那四个没有跑成的用例直接把原因写成竞争，而不
是把它折进一个阈值里。静态那一对在记档那次运行里测得 2.54 s，在六个竞争进程那次
测得 3.88 s，对照 3 s 的配额来看，安静区间自身的阈值也随机器浮动。phase 8 派给
dev3 的事已经办完：那两个用例 --
`TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` 与
`TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` -- 过去
断言的是空会话打印的状态行，而不是这一帧实际绘制的内容；现在改为断言呈现出来的渐
变帧，并锁定单次稳定值，这正是契约 10.24 所述的取向。契约 10.23 点名的那条已经用
不到的容差分支，已经按那道裁定的要求删掉了：三条规则移进一个纯粹的
`_exit_noise_findings` 辅助函数，`TestExitNoiseClassifier` 直接拿子进程的输出调
用它，于是那个过去只在 rendercanvas 退出竞态发生时才运行的过滤器，现在每个档位都
会跑到。`self.probe_ok` 那一行也已不复存在 -- 同一提交跑了两次，其中一次里，这一
行把本来能容忍的噪声变成了三个错误。

`TestProcessExitCodes.test_the_forwarded_switches_build_the_window_they_describe`
是唯一有超时历史的 ui 用例：`'running' != 'ready'` 在一次 `--quick` 运行里出现
过，在 phase 8 期间的一次 `--full` 运行里也出现过，那次是和第二个套件共用一台机
器跑的。它在交付版代码库全部五次完成的默认运行中通过，在本页取的 `--quick` 与
`--full` 运行中也通过。两次超时拦下都是跑到 ui 套件才停下，断点之前的整个套件都
是通过状态：之前代码库上 47.29 s 那次拦下打印
`suite test_ui_app 6596 ms 75 pass 0 fail 0 error 0 skip`，交付版代码库上 46.39
s 那次拦下打印 `suite test_ui_app 6685 ms 75 pass 0 fail 0 error 0 skip`，两行之
后都跟着 `BUDGET EXCEEDED ... while running suite test_ui_docks`；45.36 s 那次之
前代码库上的运行是在收尾阶段用完预算的，打印了
`suite test_ui_app 6315 ms 75 pass 0 fail 0 error 0 skip` 与
`suite test_ui_docks 3526 ms 167 pass 0 fail 0 error 0 skip`
[cache/tmp/p15_tier_before1.txt, p15_tier_after2.txt, p15_tier_before3.txt]。它
现在复用一个共享的预启动子进程，所以记档那次运行测得 0.2 ms。在**一次落在安静区
间内的见证读数**之下，任何档位都没有 cli、静态、core、render、material 或 steps
用例失败；下面的数字除非某段点明测于哪个代码库，都引自记档的那次 41.26 s 运行。

`--full` 现在默认带上自己的 120 s 超时阈值（`tests/selftest.py` 里的
`FULL_BUDGET_S`，`--budget` 仍可覆盖）：契约 10.8 以 50 s 作预算说的是交付的运
行，拿更窄档位的预算去要求更宽的档位，运行只会在中途停下。确实停在预算上的运行以
**3** 退出，并拒绝记录档位，因为一个档位的前缀并不就是那个档位：

```
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 48.11s of the 45s budget
  the budget was exceeded, this run fails

  tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier
    raise the guard with --budget 105 or run the narrower tier
```

四次都停在同一个地方：汇总之前打印
`BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`
。排在它之后的套件从未运行，用例表里只剩那四行 `steps`。这就是为什么上面的
TOTAL 行显示 `4 pass`，而同一份日志里更早的逐套件行各自都打印了 0 fail 与 0
error。这次中止还会把档位从记录表里丢掉，所以撞上超时阈值的那次运行，档位块能打
印
`default  unmeasured (no recorded run of this tier in .../cache/selftest/tier_ledger.json)`
。48.11 s 那次显示的正是这一行：它之前 49.58 s 那次拦下已经移除了 44.91 s 与
43.55 s 两次运行记下的内容，这条记录直到 48.11 s 之后的 44.06 s 那次运行才回来。
<a id="the-load-witness"></a>

### 运行环境见证读数

契约 10.30 要解决的问题是：41 s 的 tier 和 45.8 s 的 tier 在本页看着一模一样，说
的并不是同一份代码库上的同一条论断。`tests/harness.py` 现在会测量本次运行所在的
机器，`tests/selftest.py` 则把测得的结果记在 `cache/selftest/tier_ledger.json`
的 `total_s` 旁边。每条 tier 行都会把这条读数打印出来，运行报出的秒数因此连同产
生它的条件一并交上来。契约 10.31 把读数做成了一**对**：一次 tier 运行在第一个用
例之前取第一次读数，在停止采样时取第二次 -- 若是超时保护把运行停下来，就在它触发
时取，否则在最后一个 suite 之后取 -- 两次都打印、也都记录。记录表的 schema 仍然
是追加式的：`witness` 仍是起始读数，`witness_end` 以同样的形式并列在旁边，所以
phase 14 的记录在记录表里仍然读得出来。那一轮没有改动任何门禁：超时阈值仍是 45 s
（契约 10.8 后来把它移到 50 s），`--budget` 仍然只做上调，被停下来的运行仍然以
3 退出、仍然拒绝为自己的 tier 写记录，本页也没有哪个数字因见证读数而勾销。见证读
数只解释一个数字，从不勾销一个数字：
`LoadWitnessWiringTest.test_the_guard_and_the_exit_codes_are_untouched` 一旦 50
s 超时阈值、60 s 硬上限、120 s 的 `--full` 超时阈值或五个退出码有任何改动，就让
运行失败；`test_the_record_carries_the_witness_and_refuses_without_one` 一旦
`record_tier` 里真的出现某个默认比例，就让运行失败；
`test_the_end_sample_never_buys_the_run_more_time` 一旦第二次读数能改变某个判
定，就让运行失败。`tests/selftest.py` 在取结束样本**之前**就把
`budget.exceeded()` 快照进 `over_guard`，所以是先决定停止，再描述这个决定。

见证读数测量的是**同一份工作的离散度**，而不是机器身份。`load_witness()` 跑四十
次完全相同的有界工作负载爆发（一次 20000 步的整数同余运算，每 128 步做一次
`sqrt`，再加一次 128 KiB 的跨步字节数组填充与校验和，也就是
`WITNESS_BURST_ITERS` 与 `WITNESS_BURST_ALLOC_BYTES`），然后报告最差爆发相对中位
爆发的比值。CPU 更快时，中位数和最差值一起变小，比值却不动：这个读数说不出是哪台
机器跑的，只能说明这次运行期间进程拿到处理器分配有多均匀。抢占 CPU 的进程会在某
次爆发中途打断它，尾部拉长而中位数不动；严重的 CPU 超配则会让两者都动。因此这行
读数把原始数字与比值并列打印，即 `median 4.636 ms worst 28.814 ms`，另有一个较弱
的信号 `cpu ratio`，也就是实际耗时除以 `time.process_time()`。采一次这个读数大约
花 70 ms，在这一轮运行碰到任何测试之前就已经完成，所以它描述的是 tier 开始那一刻
的机器，而不是 tier 自己的那些子进程。这一对读的是同一份有界工作负载的第二遍。
`LoadWitnessTest.test_the_two_samples_are_one_workload_read_twice` 断言两次读数
带有相同的 `digest`、`iters` 与 `alloc_bytes`，所以某个数字若在两次读数之间动
了，动的是机器，不是测试。交付 tier 的实测记录里：41.42 s 那次运行的两次读数，墙
钟时间各花 70.6 ms 与 70.3 ms，42.52 s 那次的两次各花 75.4 ms 与 78.3 ms
（`cache/tmp/p15_tier_after4.txt`、`cache/tmp/p15_tier_after5.txt`）。耗时约为
45 s 预算的 0.33%，也是这一对带来的唯一开销。采样撞上自己 0.30 s 的截止时间时会
说出来：`tests/harness.py` 为一个 `truncated` 读数生成的句子形如
`N of 40 bursts cut at the 0.30s deadline`；
`LoadWitnessTest.test_the_witness_measures_a_bounded_deterministic_workload` 则
断言，一串结果只要真的以截断状态返回，这句话就会出现。截止时间只在爆发**之间**检
查，所以单次读数可能越过它：本阶段遇到的最重的负载来自一台同时跑着第二个渲染进程
的桌面，它打印出 `15 of 40 bursts cut at the 0.30s deadline`，比值为 51.03x、墙
钟时间 368.3 ms，还打印出 `19 of 40 bursts`，比值为 58.55x、447.1 ms
（`cache/tmp/p15_negprobe_trip_broken.txt`）。因此这个用例把一个读数的上界设为
`WITNESS_COST_LIMIT_S + 0.25`、把这一对设为 `2 * WITNESS_COST_LIMIT_S + 0.5`，而
不是设在截止时间本身。本页现在也留有一条截断行的打印样例。下面 tier 表中的每一条
见证读数都测满了完整的 40 次爆发；上面那一对截断的读数按原样引用 -- 那是一次带负
载的探针。什么都没测到的运行就什么都不记录：`record_tier` 会拒绝这个 tier，而不
是把缺失的一侧默认成一个干净的 1.0 -- 那等于宣称机器是安静的。自 10.31 起，
`record_tier` 还会说出缺的是**哪**一侧。真正打破那道门禁时打印的内容是

```
  tiers: default not recorded, this run measured no load witness at the start of the run, so its 44.00s has no stated condition
    harness.load_witness() returned nothing for the start sample; the guard and the exit code are unchanged
```

把 `record_tier` 的拒绝条件收窄回只看起始样本之后，这两行就是
`cache/tmp/p15_negprobe_end_gate.txt` 打印出的内容。结束样本不再为记录设门禁，这
段文字就不再点名结束侧，于是
`LoadWitnessTest.test_a_record_missing_only_the_end_sample_is_refused`、
`test_a_run_without_a_witness_is_refused_and_not_defaulted`、
`LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair`
都会因此变红。其中 `44.00s` 是那次探针交给 `record_tier` 的秒数，本页并没有声称
完成过这样的运行。剩下的两个从句
`no load witness at the start of the run and none when the run ended` 与
`no load witness when the run ended`，由同样那几个用例逐字断言，而当前代码库的任
何一次运行都没有打印过它们：一条在用的 tier 要么两端都采样，要么还没来得及写下任
何记录就中断退出。本页只展示有日志可查的那一个从句。这一条取代了 phase 14 的单样
本措辞（`cache/tmp/p14_negprobe_missing.txt`、
`this run measured no load witness`）。见证读数不读进程列表、不读环境变量、不读
CPU 数量，也不读目录列表：
`test_the_witness_itself_is_bounded_and_reads_no_environment` 断言
`load_witness` 不碰 `os.environ`、`subprocess`、`cpu_count`、`getloadavg`、
`os.listdir` 或 `platform.uname` 中的任何一个，并保持 0.30 s 的开销上限；
`test_the_guard_and_the_exit_codes_are_untouched` 对 50 s 超时阈值、
`FULL_BUDGET_S` 这个数字和全部五个退出码断言同样的事。这样，后来的阶段就无法悄悄
把这份解释变成一条借口。

这个波段是实测出来的，不是挑出来的。`cache/tmp` 下留着十次落在安静波段的读数：四
次没有竞争者的阶梯采样，分别为 1.04、1.09、1.37 与 1.09x（`p14_ladder.txt`）；四
次 tier 运行取自一台正开着团队工具调用的桌面，读数分别为 1.01、1.04、1.05 与
1.06x （`p14_quick.txt`、`p14_full.txt`、`p14_q1.txt`、`p14_q2.txt`）；另有两次
停在超时阈值上的 tier 运行，为 1.07 与 1.04x（`p14_final_quiet.txt`、
`p14_final_quiet2.txt`）。没有一个超过 1.37x。`WITNESS_QUIET_STALL` 设为 1.60x，
高于 dev4 测到的每一个安静读数，也低于六个竞争者那次停止时的 1.75x 和十六个竞争
者探针的 6.22x。本阶段留有记录的十次交付代码库运行 -- 六次 tier 运行、
`--quick`、 `--full` 与两次过滤的 `--suite static` 运行 -- 一共打印 20 个样本：
起始读数落在 1.03x 到 1.82x，结束读数落在 1.02x 到 1.76x。这 20 个里只有三个高出
波段：被超时阈值停掉那次的 1.67x 结束读数、以 42.52 s 完成那次的 1.76x 结束读
数，还有带负载的 `--suite static` 那次的 1.82x 起始读数，那次运行的结束读数则返
回 1.29x。这三个都由各自那次运行打印，没有一个改动判定，因为波段只贴标签、不做门
禁。随之而来的是两条如实说明的限制。第一条：这个统计量的阶梯并不单调。两、四和八
个短命竞争者分别读出 1.75/1.21、1.51/1.60、1.27/1.30x，中位爆发时间却从 1.72 ms
升到 2.6 ms；第二次四个竞争者的采样正好落在 1.60x 上，按规则仍算在波段之内。负载
均匀的机器读数偏低，是这个统计量本身的定义决定的，不是碰巧漏掉的。`stall` 抓到的
是偶发的抢占和严重的 CPU 超配；负载摊得足够均匀、没有任何一次爆发遭到打断时，它
会**低**报。中位数因此印在 `stall` 旁边，波段也因此只是一个标签，不是一道门禁。
这也解释了六个竞争者那次 tier 运行为什么还分得出来：让那次运行停下来的负载是偶发
的子进程抢占，正是这个统计量看得见的那类干扰。第二条：过去只有一个样本描述一次运
行的起点，这个后果是 dev4 实测出来的，不是断言出来的。上面点名的两次停下的运行读
出 1.07x 与 1.04x，都在波段内，却仍然花了 45.26 s 和 46.46 s；这两次已完成的十二
个 suite，用时从 1.06x 那次完成运行的 31.27 s 增加到 33.70 s 和 38.90 s。机器在
运行中途变忙，只会出现在 tier 秒数里，不会出现在见证读数里。契约 10.31 要求补采
结束样本，补的正是这个缺口；当前代码库的四次运行显示它确实在起作用，而不只是听起
来合理：

```
  p15_tier_after2 (stopped at the guard): start 1.32x inside the band -> end 1.67x above it, 46.39s, exit 3
  p15_tier_after5 (finished):             start 1.08x inside the band -> end 1.76x above it, 42.52s, exit 0
  p15_tier_after4 (finished):             start 1.07x inside the band -> end 1.03x inside it, 41.42s, exit 0
  p15_tier2_after5 (the recorded row):    start 1.19x inside the band -> end 1.02x inside it, 41.26s, exit 0
```

前两次当场抓住了 phase 14 的失败模式：那两次运行都把自己的起始读数称作安静，随后
又在下一个读数上直接说出机器在运行期间变忙了 --
`load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall, 40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end sample was above it, so this machine got busier while the run was going`
。第三和第四次是对照：两个读数一致的运行改说
`both inside the 1.60 quiet band`。那段措辞同样写出了带负载一侧的判定
`both above the 1.60 quiet band, this run's seconds describe a loaded machine`
；这份日志出自那次刻意加负载的探针，存于
`cache/tmp/p15_negprobe_trip_broken.txt` 第 103 行（起始读数在 40 次爆发中的 15
次上是 51.03x，结束读数在 40 次中的 19 次上是 58.55x，两串都在 0.30 s 截止时间处
切断）。那次探针用 `--budget 8` 在交付的代码库上跑了一次，当时机器上还跑着第二个
渲染进程。这次运行就是本节下文点名的那次接线破坏运行，那个 RED 用例正出自它，所
以那行成对读数出自一次真实运行，只是它并非 tier，也不打印 tier 行。所有这些行都
来自 `cache/tmp` 下的日志（`p15_tier_after2.txt`、`p15_tier_after5.txt`、
`p15_tier_after4.txt`、`p15_negprobe_trip_broken.txt`）。相反的方向也会打印出
来，而且是偶然而非设计：交付的代码库上那次 `--suite static` 运行，记录保存在
`cache/tmp/p15_static_pair.txt` 第 177 行，起始在波段之上、结束在波段之内 --
`load witness pair: start (1.82x stall, 40 bursts, median 1.883 ms, cpu ratio 0.98x), end (1.29x stall, 40 bursts, median 1.682 ms, cpu ratio 0.93x) -- the start sample was above the 1.60 band and the end sample was inside it, so this machine got quieter while the run was going`
。这正是 phase 14 那种情形的镜像一侧所用的措辞：一次运行的秒数，描述的是一台正
在安静下来的机器。那次运行打印出 69 pass / 0 fail / 0 error / 0 skip，用时 4.17
s，并以 0 退出；这次运行经过了过滤，所以不是 tier，也不写入记录表行。
`tests/harness.py:429` 处那句不成对的句子，在这台机器上从未打印到终端：
`the pair is incomplete, so this run's seconds do not have two stated conditions`
。交付代码的任何一次运行都打印不出这句话，因为交付的运行两端都采样，在缺下任何
一侧之前就会先拒绝。这句话改由测试流来驱动：
`LoadWitnessTest.test_the_description_names_the_band_and_never_invents_a_quiet_reading`
断言 `witness_pair_note(reading, None)` 会输出 `unmeasured`，绝不凭空造出结束侧
那个安静的 `1.00x` stall；记录一侧的
`test_a_record_missing_only_the_end_sample_is_refused` 也断言同一件事。dev4 把这
一条记为断言过，而不是打印过。这一对读数还有说不出来、也从不声称能说的东西：结束
读数要等最后一个 suite 返回之后才取，所以它描述的只是又一个瞬间的机器状态，没法
把一个慢 suite 归因到某段忙的区间 -- 两个样本之间，机器可能先变忙、又安静下来，
两个读数却都报告为安静，而那种情形当前代码库的任何一次运行都没打印过。上面那次
`--suite static` 运行打印的是如实说明的相反情形：起始在波段之上、结束在波段之
内，这恰恰是两个样本真正看得到的；那段看不见的中段因此仍然是一条写明的限制，而不
是一个默认的前提。这两条限制都是写明的，而不是调参绕过去的。它们都不能把一台取样
时已有人争抢的机器变成一个安静的读数，本页也没有哪个数字因为波段标签被勾销。这一
对真正改变的是：一台中途变忙的机器，如今会在停止那一行的数字旁边，打印出自己名称
的变化。

打断接线是实测的，不是断言的。契约 10.30 的那次破坏仍留在页面上：
`cache/tmp/p14_negprobe_tier.py` 把 `harness.load_witness` 换成一个什么都不返回
的函数，然后跑了真实的 `--quick` tier；那次运行打印出拒绝信息的两部分，完全没有
写记录表（
`load witness missing (a tier run records nothing without one: its seconds have no condition)`
、
`TOTAL 752 pass, 3 fail, 2 error, 13 skip (0 blocked) in 35.58s of the 45s budget`
），让当时七个 `LoadWitnessTest` 用例中的五个变红。契约 10.31 又添了四处可断开
的接线，这四处都在当前代码库上真被断开过，每一处都让一条具名规则变红，而变红的消
息点名的正是这条接线：

```
p15_negprobe_record_site.txt -- drop witness_end= from the record_tier call site
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: 'witness_end' not found in {'witness', 'budget_s'} : record_tier is called without
  the end sample: ['budget_s', 'witness']                              Ran 10 tests, FAILED (failures=1)

p15_negprobe_trip_sample.txt -- delete the sample the guard-trip branch takes
  FAIL: LoadWitnessWiringTest.test_the_run_samples_the_machine_at_both_ends
  AssertionError: 2 not greater than or equal to 3 : the run takes 2 load_witness() samples; 10.31 needs
  a start sample, one on the guard-trip path and one on the normal finish: lines [980, 1075]
                                                                    Ran 10 tests, FAILED (failures=1)

p15_negprobe_end_gate.txt -- refuse on a missing start sample only
  FAIL: LoadWitnessTest.test_a_record_missing_only_the_end_sample_is_refused
  AssertionError: True is not false : a run with one sample may not report a paired tier
  FAIL: LoadWitnessTest.test_a_run_without_a_witness_is_refused_and_not_defaulted
  AssertionError: 'end' not found in '... no load witness at the start of the run ...' : and which one
  is missing with it
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: Items in the second set but not the first: 'witness_end'
                                                                    Ran 19 tests, FAILED (failures=3)

p15_negprobe_refusal_text.txt -- remove the pair line from the exit-3 refusal branch
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: 0 != 1 : the guard-trip branch no longer prints the pair, so a stopped run states the
  machine once instead of twice (branches: [])                        Ran 10 tests, FAILED (failures=1)
```

把四处接回去，同样这几个类一起回到绿色：`Ran 23 tests in 0.489s OK`
（`p15_negprobe_restored.txt`），其中是九个 `LoadWitnessTest` 用例、十个
`LoadWitnessWiringTest` 规则与四个 `Phase15CostRuleTest` 规则。其中一处破坏值得
细读，因为它限制的是打印输出，不是门禁。删掉超时保护触发分支的采样之后，一次真实
tier 运行在调低后的 `--budget 8` 处停下，仍然打印了完整的一对
（`p15_negprobe_trip_broken.txt`：起始 51.03x，结束 58.55x，
`both above the 1.60 quiet band`），因为触发分支没有取样时，`main()` 会在判定之
后兜底再采一次读数。唯一看得见的差别，是第二行丢了它的
`(when the guard stopped the run)` 标签 -- 所以单看那次运行的文本抓不到这处破
坏，抓到它的是取样点规则，而完整的代码库会真的打印那个标签：上面那次 `after2` 运
行停在**正式版的** 45 s 超时阈值上，打印出
`load witness (when the guard stopped the run) 1.67x stall ... above the 1.60 quiet band`
。更早的契约 10.30 里也有同类破坏，留在 phase 14 的日志中：在内存里删掉读数的实
验打印出 `Ran 7 tests in 0.003s FAILED (failures=3, errors=2)`，伪造一个干净的
`1.00` 则打印出 `Ran 7 tests in 0.012s FAILED (failures=2)`；删掉
`witness=witness,` 这个实参，恰好让一条规则变红，
`test_the_record_carries_the_witness_and_refuses_without_one` 报告
`'witness' not found in {'budget_s'}`。那一行恢复之后，两个 suite 又回到
`Ran 44 tests in 0.977s OK`。

摘要还会逐个用例打印三个 tier 的数字以及它们之间的差距，数据取自
`cache/selftest/tier_ledger.json`：每一次未过滤且完成过的运行，都记录下自己实测
的每用例秒数和自己的见证读数；`tiers` 块则列出这次运行没测哪些用例，以及另一个
tier 为这些用例花掉的秒数。自契约 10.31 起，那一行的见证读数部分是一对：
`load witness 1.07x stall at the start and 1.03x when the run ended (band 1.60: the machine stayed inside the band), 40/40 bursts, median 1.756/1.752 ms`
。没有任何已记录运行测过的用例会打印成 `unmeasured`，绝不会打印成零（契约
9.5）。没有见证读数却完成过的记录，打印
`load witness not recorded with this run (it predates contract 10.30)`，而不是打
出一个自己并没有测过的比例；只带起始读数的记录，打印
`end sample unmeasured (it predates contract 10.31)`。后两个从句由
`LoadWitnessTest.test_the_tier_line_prints_the_witness_with_the_seconds` 断言；
当前代码库的任何一次运行都不会打印它们，因为 dev4 的本地记录表是在 10.31 的代码
上重建的，如今每一行都带着每一对的起始侧与结束侧。记录表里的这几行，按各次运行自
己打印出来的样子写：
`quick 29.90 s, 1179 cases, load witness 1.37x at the start and 1.39x when the run ended`
（`2026-12-21T05:47:13Z`）、`default 32.51 s, 1190 cases, 1.23x -> 1.37x`
（`05:44:31Z`）与 `full 54.12 s, 1198 cases, 1.66x -> 1.53x`（`05:45:28Z`）。三
次都是当前代码库的运行，取在锁定正式版烘焙件数量的用例退役之后，且每个 tier 都重
新测过，没有沿用更旧的日志。三次在两端都落在 1.60 波段之内，这一点由 `--quick`
运行自己的 `tiers` 块打印 [cache/tmp/q_final.txt]。第四次运行是 `05:53:47Z` 的
`--full`，重新验证了同样的 1198 pass / 0 fail / 0 error / 0 skip 与退出码 0，用
时 54.83 s，而这次运行的两个见证读数都在波段之上（1.63x -> 1.71x）；本页没有引用
过它的秒数，这正是 10.30 所要求的。这几行记录表数据正是一组对照：

* `--full` 相对交付的那次运行：**多 8 个用例、用例时间多 11.69 s、实际耗时多
  21.61 s**。这两个数由 `--full` 运行自己的 tier 块打印
  （`cache/tmp/f_final.txt`）。它的用例表把这八个列为
  `TierSweepTest.test_every_shipped_tier_loads_and_frames_through_the_cli` 249.8
  ms （四个 tier 全部通过一个活的 CLI 会话加载并出帧）、三个
  `test_cli_vram_pressure` 扫描（`FullSelectionPressureTest` 5768.8 ms、
  `EvictionChurnSurvivalTest` 2019.4 ms、 `FullSelectionEvictionTest` 1867.1
  ms）、三个 `test_gates_wired.WholeTreeNamingGateTest` 用例
  （`test_the_cross_reference_gate_resolves` 1057.3 ms、
  `test_the_gate_states_its_own_counts` 4.8 ms）、
  `test_no_file_fell_out_of_the_syntactic_scan` 0.0 ms（这条读的是另外两个刚遍历
  过的记录表）、再加上
  `test_material_columns.ElementRangesColumnTest.test_asset_A_columns_agree`
  726.5 ms。本页早前列出的三行不见了：`RealAssetTest.test_other_tiers_load` 和两
  个 `UnboundedCacheControlTest` 用例，它们随自己断言的已发布烘焙件数量一起退
  役。 `--full` 加的是覆盖面，不加深任何断言：`--full` 关闭时，没有任何 default
  用例会拿到更弱的主体。本段此前引用的 phase 14 那一对（多 7 个用例值 17.95 s，
  对应 66.22 s 的 full 运行）已由上面这组数字取代，那组数字出自当前代码库的一次
  运行。
* 交付的那次运行相对 `--quick`：**多 11 个用例、用例时间多 3.31 s、实际耗时多
  2.61 s**。这对数字取自当前记录表，quick 29.90 s 对 default 32.51 s，也是那次运
  行自己打印的。两个数字里实际耗时的噪声更大，因为它还带着 Qt 子进程；能加总的是
  用例时间。这 11 个全是已发布资产 tier 的用例：`FallbackParityTest`（4 个）、
  `RealAssetTest`（4 个）、 `GuiLinkageTest` 那一片、唯一的
  `TightBudgetPressureTest` 用例，还有 `ShippedShapeParityTest` 的副本记录表。退
  出码 4 就是为它们设的。它们各自落在哪几秒，要按交付运行自己的逐用例表来读：
  `RealAssetTest` 1785.6 ms（其中 1550.2 在 `test_drawn_real_nodes_render`）、唯
  一的 `TightBudgetPressureTest` 用例 1212.0 ms、 `FallbackParityTest` 合计
  310.4 ms，还有 `GuiLinkageTest` 那一片 2.1 s 的子进程。某个 tier 已记录的运行
  若没测过某个用例，表里会打印 `no recorded default run measures it either`，而
  不是硬塞给它一个秒数。

有约束力的那组切片，是契约 10.8 在合并后的 `d1c86f9` 代码库上重切出来的，10.26
又把它作为裁定重述了一遍：core 4 s、render 4 s、ui 11 s、cli 20 s、static 3 s 与
steps 3 s，加总 45 s，而交付的 tier 要守的时限护栏是 50 s。10.8 把这 5 s 留作时
钟余量，没有把它当成一份额度。10.8 的第 7 轮段落记下 `4082ce3` 上一次完成运行实
际花掉的时间：用测试框架自带的离屏插件分别是 54.19、60.85 与 61.55 s，用真实窗口
是 78.13 s。这两个数都超出了加总，也超出了时限护栏。所以下面的数字只把这些切片当
作分布来引用，不据此宣称这个 tier 通过了它们。更旧的 phase 8 那一行还在同一节里
（ui 16 s、cli 16 s、steps 2 s），那里已标为取代，在本页不占任何预算。
`test_cli_vram_pressure` 不单独占一行：它的 default 用例已经算进 cli 这个数字。

dev4 的每个 suite 都通过，self test 也没有哪一行处于阻塞：这次运行所依赖的契约成
员，没有一个仍未交付。七个 default 跳过全是 tier 门禁，没有一个出自资产缺口或兄
弟还缺的部分。已记录的 default 运行相对 45 s 时限护栏测得 41.26 s，这一对读作起
始 1.19x、结束 1.02x。交付的代码库上有五次跑完的运行，读数都是 786 pass / 0 fail
/ 0 error / 7 skip（0 blocked），退出码都是 0。 phase 9 带来的 ui 收益仍在，仍
记在 dev3 名下，与 dev4 的改进无关：`3b2033a` 预启动共享的子进程，不只为
`main()`，也为 unittest 运行器。ui 这一对因此从本页早先记录的 17.39 s，降到五次
跑完记录的 9.06 到 9.97 s。本页过去记着两处 `test_ui_app` 失败（dev3 的 4.3 与
4.6 断言），如今它们是通过的用例，75 pass 与 0 fail；phase 8 的记录是 64 pass 与
2 fail。44.99 s 那次运行、九次 43.05 到 45.66 s 的运行，还有 45.08 s 的预算中
止，都留在上面的记录表里，讲的是 phase 8 那个代码库的历史，不是这个代码库上交付
的数字。那九次里， 44.31 s 那次出过一次 dev4 自己的 `test_static_rules` 矩阵失
败：一个用例移动之后， README 的行还没有从映射重新生成。所以上面的需求矩阵是由那
组自我保护的辅助函数（`REQUIREMENT_MAP`、`_matrix_row` 与 `_status_cell`）重新生
成的，不是手工重敲；本阶段从 in flight 移到 proven 的那两行也是这样来的。某次运
行把 `ATREEVIEWER_ASSETS` 指向空目录，仍然能通过它能通过的每一行：README 重基之
后，在当前代码库上重取时，`--suite static` 打印
`suite test_static_checks 2132 ms 18 pass 0 fail 0 error 0 skip`、
`suite test_static_rules 480 ms 46 pass 0 fail 0 error 0 skip` 与
`TOTAL 69 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.33s of the 45s budget`
-- 这里的 69 行是两份文件共 64 条规则加上五条 step 行。与它并列的还有交付代码如
今没能给出的那一对读数：
`start (1.03x stall ... ), end (1.29x stall ... ) -- both inside the 1.60 quiet band`
。随后这次运行以 **4** 退出，给出
`NOT GREEN: no shipped asset evidence in this run (exit code 4)`，点名
`missing tiers A,B,C,D`，列出它查看了哪些目录，又给出两条可走的路 -- 这正是
`AssetGateTest` 要从外部证明的那个负例。[cache/tmp/p15_static_gate.txt] 还是这两
个文件，这次已发布资产就位，按验收项 4 的常规 static 门禁跑，打印
`TOTAL 69 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.17s of the 45s budget`
，并以 0 退出。 [cache/tmp/p15_static_pair.txt] wave A 那个代码库在已发布资产就
位时重取了同一个常规 static 门禁，打印
`suite test_static_checks 2102 ms 18 pass 0 fail 0 error 0 skip`、
`suite test_static_rules 515 ms 53 pass 0 fail 0 error 0 skip` 与
`TOTAL 76 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.22s of the 45s budget`
，并列着
`start (1.06x stall ...), end (1.27x stall ...) -- both inside the 1.60 quiet band`
，同样以 0 退出：这里的 76 行是两份文件共 71 条规则加上五条 step 行，多出的七条
就是 `FrameEvidenceGateTest`。 [cache/tmp/p16_static_pair.txt] 前面提到的那个空
资产负例属于 phase 15 那个代码库的日志；dev4 没有在这里重取，也直说了这一点，而
不是沿用它的 4.33 s。

逐 suite 的计时来自记录在案的这次 41.60 s 交付运行，也就是记录表里时间戳为
`2026-11-30T17:57:02Z` 的 `default` 条目。它的见证读数（witness）起始 1.04x、运
行结束时 1.52x：两者都在 1.60 安静区间内，数值却随运行推进往上漂。旁边并列的一列
来自 156.40 s 十六竞争者探针，测的是同样的 suite 计时器 -- 那一份出自契约 10.30
的 phase 14 日志，单样本 6.22x。dev4 没有在当前代码库上重跑十六竞争者探针，也直
说了这一点，而不是悄悄把那一列沿用过来。切片一列对照契约 10.8，即这一节在合并的
`d1c86f9` 处重切、由 10.26 批准的那一组（core 4 s、render 4 s、ui 11 s、 cli 20
s、static 3 s、steps 3 s）：

| suite | 条目数 | ms，记录在案的那次运行 | ms，phase 14 带负载探针 | 切片 |
|-------|-------|----------------|--------------------------|-------|
| `test_cli_end_to_end` (dev4) | 98 pass，2 skip | 14889 | 128733 | cli 20 s |
| `test_cli_empty_session` (dev4) | 20 pass | 2301 | 2863 | cli 20 s |
| `test_cli_vram_pressure` (dev4) | 7 pass，5 skip | 1551 | 1701 | cli 20 s |
| **cli 三件套，求和** | 132 行实测 | **18741 (18.74 s)** | 133297 (133.30 s) | **cli 20 s** |
| `test_static_rules` (dev4) | 53 pass | 571 | 434 | static 3 s |
| `test_static_checks` (dev4) | 18 pass | 2528 | 2290 | static 3 s |
| `test_format_synthetic` (dev4) | 31 pass | 97 | 85 | core 4 s |
| `test_core_format` (dev1) | 139 pass | 2342 | 2386 | core 4 s |
| `test_material_columns` (dev1) | 8 pass | 1621 | 1140 | core 4 s |
| `test_channels_synthetic` (dev1) | 27 pass | 124 | 309 | core 4 s |
| `test_render_channels` (dev2) | 81 pass | 1433 | 1517 | render 4 s |
| `test_render_debug` (dev2) | 45 pass | 1424 | 1380 | render 4 s |
| `test_render_voxel` (dev2) | 29 pass | 332 | 344 | render 4 s |
| `test_ui_app` (dev3，当前代码库已不再有的一个 suite) | 78 pass | 6571 | 6246 | ui 11 s |
| `test_ui_docks` (dev3) | 167 pass | 4029 | 3681 | ui 11 s |
| steps、四个资产与 JSON 演示 | 5 pass | 1545 | 1752 | steps 3 s |

这张表上次生成之后，有三处条目数变了。一处来自 dev4 自己的 phase 16 wave A 工
作： `test_static_rules` 从 46 涨到 53 pass，涨的正是裁定 10.32 向接口 3 要求的
那七条 `FrameEvidenceGateTest` 规则。另外两处来自本分支起步时所在的合并基线
`7471529`，不是测量噪声： `test_core_format` 从 129 到 139 属于 dev1，
`test_ui_app` 从 75 到 78 属于 dev3，两者都从 main 带进来。带负载那一列的 128733
与 434 ms，对应 phase 14 那个代码库 96 用例与 37 用例的形状，这也是那一列标成日
志、而不是标成对照的原因之一。除了这两处，没有别的兄弟 suite 在这两列之间改过数
量。上面两列之间，每条兄弟行报出的秒数动了 0 到 24%，`test_cli_end_to_end` 却动
了 7.4x，因为带负载那一列量的正是 Qt 与 CLI 子进程抢不到核心时的情形。

format 5 那一波改写了整列条目数，上面的表还没跟上：当前代码库的一次 default 运行
测得 1227 个用例 -- `test_cli_end_to_end` 126（1 skip）、
`test_cli_empty_session` 31、 `test_cli_vram_pressure` 4 pass 与 3 skip、
`test_static_rules` 59、 `test_static_checks` 19、 `test_format_synthetic` 32、
`test_core_format` 186、 `test_material_columns` 12（1 skip）、
`test_channels_synthetic` 28、 `test_render_channels` 124、`test_render_debug`
56、 `test_render_voxel` 76、 `test_render_selection_highlight` 25、
`test_ui_docks` 282、`test_ui_warmup` 30、
`test_fixture_shape` 20、 `test_model_strings` 55、`test_refusal_surfaces` 26、
`test_gates_wired` 14（3 skip）、 `test_run_audit` 6、`test_cli_draw_cover` 2 与
`test_cli_draw_proxy` 5，加上五条 steps 与演示行 -- `tests/test_ui_app.py` 的那
78 行是退役，不是重新分配；31 个从某个资产读取已发布烘焙计数的用例，也随它们锁
定的断言一起消失了。上面的秒数列仍停在 phase 16 记录给它们的位置。

把接口 3 的两边并排放到同一台机器、同一条命令上，因为只有 tier 才能回答“这一次改
动给套件买到了什么”：把 `atreeviewer/cli/controller.py` 与
`tests/test_static_rules.py` 检出回基线（46 条 static 规则，任何地方都没有
`pixel_evidence` 关键字）时，这个 tier 打印
`TOTAL 799 pass, 0 fail, 0 error, 7 skip (0 blocked) in 42.38s of the 45s budget`
，同一份输出里并列着
`start (1.04x stall ...), end (1.37x stall ...) -- both inside the 1.60 quiet band`
，三件套为 15052 + 2344 + 1522 = 18918 ms。随后交付的代码库跑了四次：
`TOTAL 806 pass, 0 fail, 0 error, 7 skip in 41.23s`（trio 18622 ms，pair 1.03x
与 1.34x）、`41.85s`（trio 18606 ms，pair 1.90x 与 1.34x，所以那次开始时机器是忙
的、后来变安静了）、`43.15s`（trio 19508 ms，pair 1.07x 与 1.57x），最后一次就是
上表记录在案的 `41.60s`，trio 为 14889 + 2301 + 1551 = 18741 ms，pair 1.04x 与
1.52x。 [cache/tmp/p16_tier1.txt] [cache/tmp/p16_tier_before1.txt]
[cache/tmp/p16_tier_after1.txt] [cache/tmp/p16_tier_after2.txt]
[cache/tmp/p16_tier_final.txt] 交付代码库四次运行的 trio 落在 18.61 s 到 19.51 s
之间，唯一那次 before 运行的 18.92 s 就在这个区间里。所以接口 3 既没有可测地缩
短 cli trio，也没有把它拉长；同一代码库两次运行之间就有 0.90 s 的散布，比 before
运行显示的任何差距都大，而那一对跨在波段两侧的读数，正是为了让读者看到这种情
形。这是预期的形状，而不是遗漏了什么节省：CLI 是唯一一个总是要求证据的消费者，
trio 画的每一帧都有某个断言在读取，所以接口 3 省掉的那份工作从来就不在 trio 的
20 s 里。 leader 在合并的代码库上测得 20.83 s，本分支的 trio 测得 18.61 到 19.51
s，这段差值里没有一分应该归因于接口 3；接口 3 买到的是上表那一帧交互帧， 56.03
ms 中的 55.30 ms，而这一帧压根不在 cli 切片里。

本页引用过数字的十次 default 运行里，有三次撞到时限护栏，所以它们的 suite 行只是
tier 的一个前缀而非 tier 本身，而那个负面发现就在前缀里。phase 14 的日志保留下
来，是因为 10.31 点名这一对要解释的那个失败正是它们，它们就是这种情形的样本：单
样本 1.75x 读数下 45.86 s 的那次停止，`test_ui_app` 截断之前已花掉 core 4.63 对
4 s、render 3.72 对 4 s、static 3.88 对 3 s，dev4 的 cli trio 26.20 对 20 s；
1.07x 读数下 45.26 s 的那次停止，core 4.74 对 4 s、render 3.74 对 4 s、static
3.57 对 3 s、trio 21.65 对 20 s，`test_ui_app` 以 6.66 s 完成，`test_ui_docks`
就此截断；1.04x 读数下 46.46 s 的那次停止，core 5.02 对 4 s、render 3.96 对 4
s、static 4.51 对 3 s、trio 25.41 对 20 s，停在 `test_ui_app` 内部。那个发现出自
后两次：那三次运行和这个代码库 42.80 s 那次完成运行共同测过的十二个 suite -- 那
张表除 `test_ui_app`、`test_ui_docks` 与 steps 行之外的每一行 -- 在完成的那次运
行里合计花 31.27 s，在 1.07x 那次停止里 33.70 s，在 1.04x 那次停止里 38.90 s；单
个行也以同样方式移动（`test_cli_end_to_end` 从 17426 ms 到 20826 ms、
`test_static_checks` 从 2221 到 3663、`test_core_format` 从 2252 到 3068）。因此
一个安静波段的读数并不能保证一次跑完，而[运行环境见证读数](#the-load-witness)一
节的第二条限制，正是这样出自那些日志，而不是出自某个机器模型。

本阶段自己那几次停下来的运行，配上那一对读数，也指向同一件事；而且这些数字是打印
出来的，不是推断出来的。那次 before 代码库运行起始样本 1.19x，停在 47.29 s，截断
之前仍打印了三行 cli：`test_cli_end_to_end` 20530 ms、`test_cli_empty_session`
3108 ms、`test_cli_vram_pressure` 1799 ms，也就是 trio 25.44 s，对照 20 s 的切
片；然后就是
`BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`
。停在 46.39 s 的交付代码库运行打印了 19318、2727 与 1740 ms -- 23.79 s 的 trio
-- 同样停在这个 suite 里，而它的起止读数对正跨在波段两侧：起始时 1.32x 在波段
内，护栏叫停这次运行时 1.67x 已在波段之上。第三次停止来自 before 代码库，那次
45.36 s，形状不同：它跑完了全部十四个 suite 与 775 个用例，trio 行打印出 23.97
s，时钟是在收尾阶段越过 45 s 的，所以根本不打印
`BUDGET EXCEEDED ... while running suite` 那一行，只有
`TOTAL 775 pass, 0 fail, 0 error, 7 skip (0 blocked) in 45.36s of the 45s budget`
、单样本起始见证读数 1.03x，以及通用的前缀拒绝，因为那个本可以给出更多结论的完
成样本，正是本阶段新加的代码。在交付的代码库上，完成这条路径时会打印
`load witness (when the run ended)`，五次完成过的运行都带着这个标签。所以两个代
码库每一次停下来的运行里，trio 都超出切片；而这一对读数让读者看到的，是那次运行
在收尾阶段变安静了还是变忙了。 [cache/tmp/p15_stop_suites.txt]

对照那些切片，就用这一节自己的分组 -- 下面每个数字都取自某次运行打印的 suite
行，因此各组的和就是那些行的和 -- 记录在案的 41.26 s 那次运行，起始 1.19x、结束
1.02x，读出 core 3.50 对 4 s、render 2.94 对 4 s、ui 9.06 对 11 s、static 2.54
对 3 s、steps 1.56 对 3 s，而 dev4 的 cli trio **21.34 对 20 s**：六组里有五组都
落在切片内，越界的只有 trio。[cache/tmp/p15_group_sums.txt]

同一套求和取自本阶段记录下的每一次运行，切片的对照也不挑最宽松的那一行 -- 一个组
越界，就以它自己那次运行打印出的越界为准；两次停下来的运行也只列出打印过的东西：

| 运行（总时长，见证读数对） | core / 4 s | render / 4 s | ui / 11 s | cli trio / 20 s | static / 3 s | steps / 3 s |
|---|---|---|---|---|---|---|
| before 代码库，47.29 s 停止，1.19x -> none | 未打印 | 未打印 | 未打印 | **25.44** | 未打印 | 未打印 |
| before 代码库，45.36 s 停止，1.03x -> none | **4.26** | 2.61 | 9.84 | **23.97** | 2.73 | 未打印 |
| before 代码库，45.00 s，1.41x -> none | 3.72 | 3.14 | 10.44 | **22.81** | 2.92 | 1.64 |
| before 代码库，44.23 s，1.04x -> none | 3.68 | 3.20 | 9.21 | **22.84** | **3.40** | 1.57 |
| 交付，46.39 s 停止，1.32x -> 1.67x | 未打印 | 未打印 | 未打印 | **23.79** | 未打印 | 未打印 |
| 交付，41.42 s，1.07x -> 1.03x | 3.33 | 2.91 | 9.56 | **21.19** | 2.55 | 1.55 |
| 交付，42.52 s，1.08x -> 1.76x | 3.79 | 3.26 | 9.91 | **20.83** | 2.78 | 1.67 |
| 交付，43.74 s，1.04x -> 1.03x | 3.62 | 3.06 | 9.97 | **21.97** | **3.09** | 1.68 |
| 交付，43.56 s，1.03x -> 1.02x | 3.65 | 2.80 | 9.81 | **22.47** | 2.89 | 1.62 |
| 交付，**41.26 s 记录在案**，1.19x -> 1.02x | 3.50 | 2.94 | 9.06 | **21.34** | 2.54 | 1.56 |

cli trio 在测到它的八次运行里全部越界，两个代码库都是。10.31 派下来的那些削减，
要处理的正是这个发现。记录在案的那次运行里，交付的代码库里没有别的东西越界；另有
两格在别处越界：43.74 s 那次运行的 static 为 3.09 s（对照某次 before 代码库运行
的 3.40 s，所以新增的九条规则并没有造成那一格），以及 before 代码库 45.36 s 那次
停止的 core 为 4.26 s（交付的每一次运行都读出 3.33 到 3.79 s）。窄 tier 在这一列
上没有可比性：`--quick` 打印 13.38 s 的 trio，因为它跳过的十三个用例里有十二个落
在那三个 suite 里，而 `test_cli_vram_pressure` 在那里塌到 0.3 ms；`--full` 打印
41.38 s，因为它跑的是 default tier 留下的那七个。所以只拿 default tier 对照切
片，正如 10.16 所要求的。

这次改动之后最紧的切片仍然是 dev4 的 cli trio，和改动之前一样；10.31 要求 dev4
把秒数买回来，而不是去争论这一刀。两个代码库在交付的 tier 里互相对跑，同样的命
令、同样的已发布 45 s 时限护栏、没有 `--suite` 收窄，因为裁定按交付的数字计算：
before 代码库（`9f178e9`）打印出 22.81 s 的 trio（总时长 45.00 s）、22.84 s
（44.23 s）与 23.97 s（跑完全部十四个 suite 却仍然越过时限的那次 45.36 s 运
行），外加停下来的那次 25.44 s；交付的代码库（`40514a5`）打印了 20.83 s（42.52
s）、21.19 s（41.42 s）、21.34 s（41.26 s，记录在案的那次）、21.97 s（43.74 s）
与 22.47 s（43.56 s），加上护栏叫停那次的 23.79 s。before 代码库三次完成运行的
trio 平均 **23.21 s**，after 代码库五次完成运行的 trio 平均 **21.56 s**，所以那
些削减买回了 **1.65 s** [cache/tmp/p15_tier_ab_summary.txt,
cache/tmp/p15_tier_ab2_summary.txt -- the two batch drivers that took all ten
runs, each with its per-suite rows, witness pair and exit code]，逐 suite 的行也
随之移动：`test_cli_end_to_end` 从 18177.6 到 19387.2 ms 变成 16753.7 到 18428.8
ms，`test_cli_empty_session` 从 2785.5 到 2976.3 ms 变成 2298.1 到 2455.0 ms，
`test_cli_vram_pressure` 从 1677.9 到 1795.5 ms 变成 1571.7 到 1686.2 ms。**这不
是那个 18.5 s 的目标**：本阶段打印出的最好一次是 20.83 s，比目标超 2.33 s，记录
在案的那次超 2.84 s。作为本页保留的历史，trio 在 phase 10 的六次运行之间是 17.16
到 18.37 s，在 phase 13 的六次完成运行之间是 20.25 到 22.53 s，在 phase 14 两次
完成运行里是 21.07 与 21.84 s，在 leader 那次合并运行（单样本 1.45x）里是 19.44
s。

本阶段省下的每一秒都写明来自哪个 fixture、子进程还是采样；每一项都在交付 tier 的
一次 before 代码库运行与一次 after 代码库运行里实测出同一个数，而不是估算：

| 削减项 | before 树 | 交付的树 | trio 中的净收益 | 属于谁的行 |
| --- | --- | --- | --- | --- |
| `LoadWitnessTest`：九个用例里现有八个改读 `setUpClass` 采的那一对，不再让七个用例各自再付一次新的 40 次爆发采样 | 类行 495.5、530.1、543.2 ms，没有共享采样 | 类行 145.0、149.3、153.5、156.2、158.9 ms，**外加** suite 计时器现在带上的那一共享对（140.9 到 153.7 ms） | **0.23 s**（用例行上减掉 0.37 s，其中 0.14 s 又以 suite 残留的形式回来） | `LoadWitnessTest` 的类行与 `test_cli_end_to_end` 的 fixture 残留 |
| `harness.gpu_adapter_present()` 为整个进程缓存一个肯定答复，于是 `test_cli_empty_session` 的类 fixture 不再重新枚举 Vulkan | 类 fixture 残留 2773.3、2819.2、2964.9 ms | 2289.0、2359.4、2379.0、2386.2、2445.8 ms | **0.48 s** | suite 计时器减去用例行，也就是 fixture |
| `PackageEntryTest.test_selftest_flag_forwards_arguments` 让一个子进程转发 `--selftest --list --suite cli`，而不是完整的 `--selftest` | 用例行 544.5、555.8、586.7 ms | 376.7、385.2、395.8、445.2、494.3 ms | **0.14 s** | `test_cli_end_to_end` 内部的一个用例行，含子进程 |

0.23 + 0.48 + 0.14 = **0.85 s**，即 1.65 s 里有 0.85 s 能归到那三处点名的改动
上；残留已按净额退回计算，而 dev4 只说明余下的是什么，不作论断：前后比较里唯一反
而变糟的一行是 `test_cli_end_to_end` 的残留本身（before 树上为 177.0、180.7 与
186.5 ms，交付的树上为 291.8 到 337.4 ms，+0.14 s），第一行从用例行里减掉的那一
对共享见证读数，正是回到了这里；余下约 0.8 s 落在任何 phase 15 改动都没碰过的逐
用例耗时里（`GuiLinkageTest` before 为 6352.0 到 7245.4 ms，after 为 5909.8 到
6476.3 ms）-- 这是团队正在使用的那台桌面机上，一次运行与下一次运行之间的浮动，不
是一笔削减。[cache/tmp/p15_class_sums.txt]

余下的秒数花在哪里，答案取自那次已记录运行自己打印的行，这样这笔缺口就能对照一次
打印来核对：21.34 s 里有 3.02 s 没被任何用例行记下，属于类 fixture（其中 2.36 s
在 `test_cli_empty_session`，它在第一个用例之前建起一个会话并探测适配器）；用例
行的大头落在几个把时间花在真实子进程或真实绘制的类上 -- `GuiLinkageTest` 6168.3
ms，其中三个用例占 5874.7 ms（2082.7 活 shell、2026.6 离屏窗口、1765.4
`--exit-after` 有界 shell），各带一个 Qt 子进程；`PixelEvidenceTest` 3121.8 ms，
其中 1862.9 ms 属于 `test_channels_are_mutually_exclusive`（1088.8）与
`test_alpha_clip_discards_fragments`（774.1）：两个 GL 程序，断言针对的*就是*它
们回读出来的像素；`RealAssetTest` 在那份记录里 2315.9 ms，其中 1737.7 ms 在
`test_drawn_real_nodes_render`：这个用例解码正式版资产，再沿真实的上传路径为一个
选中集出一帧（这个类现有四个用例；数量断言随读取的烘焙数字一起退役之前有七个。
2026-12-21 的交付运行上是 1785.6 ms，同一用例占 1550.2 ms）；`NewVerbTest`
1565.2 ms，其中 1418.9 ms 在 `test_debug_layer_grammar`；`PackageEntryTest`
1430.1 ms，在上面那个之后还有四个子进程（320.9 `--cli`、276.7 `--info`、273.4
json stdio、445.2 收窄后的 `--selftest`）；`TightBudgetPressureTest` 在那份记录
里 1229.2 ms，其中 1181.4 ms 在
`test_crossing_the_budget_evicts_and_reports_it`，即契约 10.27 的 40 次上传/35
次驱逐证据（那个用例和它的两个同组用例已随锁定的叶行集合一起退役；2026-12-21 的
运行上，这个类只剩那一个用例，计 1212.0 ms）；`ControllerBehaviourTest` 600.2
ms，其中 477.8 ms 在
`test_a_map_path_that_vanished_still_degrades_without_an_error`； `EnvelopeTest`
592.5 ms，摊在三个一次性命令形态上，各约 192 ms；九个 `LoadWitnessTest` 用例合
计 153.5 ms。[cache/tmp/p15_trio_classes.txt]

要关掉最后的 2.33 s，代价是下面之一：删掉或池化那些子进程，但子进程正是让这些承
诺成为外部承诺、而非进程内断言的东西（10.29 针对 vram 那几个类正好回答过这个问
题，答案是 no）；缩小以像素为断言的那些帧；缩短 `--exit-after` 用例的那段窗口，
那段窗口用来证明保护能约束一个活 shell；或者放弃真实资产的解码工作。dev4 一件都
没做，所以本页把 20.83 s 记为交付的树上打印过的最好 trio，把 21.34 s 记为记录在
案的那次；这个数仍比合并裁定保留的 20 s 超 6.7%。本页也直白地说：想在正式版的 45
s 保护之内做到 18.5 s，要拿一个行为承诺来换，所以本阶段按 10.31 的要求停在缺口
处。这些没有一项是新的 cli 产品工作 -- 本阶段没碰过 `atreeviewer/**` -- 这一组是
dev4 自己的；而契约 10.8 的规则指向上面点名的那些削减，不是把切片再重切一次。这
一对给 tier 添的开销，要从这项取舍的两边各说明一次：头部比原先多取一次采样（记录
在案的那次运行里，实际耗时为 71.6 ms 与 72.9 ms，对照 before 树打印的 68.6 到
72.9 ms 单样本，即 +72.9 ms -- 占 45 s 保护的 0.16%；五次完成过的交付运行打印出
的头部对为 140.9 到 153.7 ms）；而共享的 `setUpClass` 那一对的 140.9 到 153.7
ms，落在 `test_cli_end_to_end` 的残留里。与此同时，过去七次逐用例采样要付的类
行，从 495.5-543.2 ms 降到 145.0-158.9 ms。这三行按净额加起来，交付的 tier 比它
取代的单样本 tier *便宜*约 0.16 s，而不是更贵。至于测两个瞬间而不是一个 -- 是那
四条 `Phase15CostRuleTest` 规则把这件事约束在这里的。裁定算账用的 cli 数字取
suite 计时器之和，不取实际耗时，因为实际耗时还带着解释器启动与合成资产准备。

需求 8.2 要求 default self test 在 60 s 之下。dev4 在当前代码库上用正式版保护测
出的最差 default 运行，就是停在 47.29 s 的那次 before 树运行 -- 本阶段三次停下来
的运行花了 47.29、46.39 与 45.36 s，每次都以 3 退出且没有任何用例失败 -- 所以即
便那里也有 **12.71 s 的余量**；交付的树上，停止发生在 46.39 s，余量 13.61 s。五
次完成过的交付运行落在 41.26、41.42、42.52、43.56 与 43.74 s：相对这条需求有
**16.26 到 18.74 s 的余量**，相对契约 10.8 的保护有 1.26 到 3.74 s；phase 14 两
次完成的运行在这个保护内剩 2.20 与 3.27 s，两次完成的 before 树运行只剩 0.00 s
（45.00 s，时钟用尽）与 0.77 s。156.40 s 那次探针不是这条需求的反例：它只有抬高
保护才能跑到，这也是它自己的 tier 行打印
`under a raised --budget 180.00 rather than the tier guard 45` 的原因。按契约
10.29，见证读数上线之前，该代码库上有过几次安静运行（37.07 到 39.02 s，leader 的
测量），同一需求在那里留下 20.98 到 22.93 s。`--full` 跑的是它自己的 120 s 预
算，上文 tier 表引用的 62.95 s 虽高于需求 8.2 的 60 s，却并不是 8.2 问的那个数
字： 8.2 与 10.16 都以 default 调用方式签认。本小节的余量算术取的是 45 s 保护下
的 phase-15 历史，其中有两句话把一次停下来的运行所花秒数，当成了完成一次的耗费；
契约 10.94 正是让那种读法失效的规则，而 10.94 自己的表里带着这个 tier 第 7 轮完
成的运行；原本装着它们的那份带日期日志已退役。契约 10.8 对成员的要求没有变：长过
自己那个数字的组，削减的是 setup 与子进程开销，而不是断言，并在报告里说明这一
点；也没有人把腾出的秒数花在更多的子进程上。

一帧的实测开销属于这台机器，不属于 tier，而且最后一次重新探针用的是 phase 10 的
树（`33f02c7`），所以本段前半的探针数字都来自那棵树 -- dev4 没有为本轮重测它们，
并且直说了这一点，而不是把它们当作在 `7ab3437` 上测得的结果。它们是：启动一个空
闲的 CLI 子进程花 0.17 s，而**全新子进程里的第一条 `render` 命令花 1.95 到 3.08
s**，因为建起设备与渲染器的正是这条命令（2144 ms 对应一张 1280x800 的 png、1952
ms 对应一张 96x64 的 png，这是一对探针里的数字；另一对里，一张 1280x800 的 png
花了 3078 ms）。这条命令内部的绘制在两种尺寸下都是 69 到 72 ms；一条*更晚*的
1280x800 `render` 命令，命令时间花 65 到 75 ms，绘制占 0.25 到 0.29 ms，而一条更
晚的 96x64 命令花 2.1 到 2.4 ms。进程内，一次冷的 `get_device()` 测得 2.60 s，一
次热的测得 0.0000 s；在任何一帧之前建好的 `HeadlessController()` 花 0.068 s，且
根本没有设备；那台热设备上第一次 `render_to_target(1280, 800)` 花 0.482 s，第二
次 0.056 s。一次合成的 `load` 花 10 ms。所以决定开销的是设备，而不是像素；phase
8 加进来的那些秒数，就是产品开始绘制的那些帧。逐用例的实测差值，是拿记录在案的
41.26 s 那次运行对照 before 树上的对应项得出的（本段引用的 phase 13 数字在有出入
处照旧保留，并标明出自那一份记录）：dev4 自己的
`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` 在 phase 13 的树
上是双峰的 -- 一次完成的运行里 704 ms，另外五次里 1963 到 2192 ms -- 而本阶段没
有任何一次运行到达快模式：打印用例表的八次 default 运行里，它在 before 树上是
2071.5、2084.4 与 2195.1 ms，在交付的树上是 1932.2、2026.6、2060.9、2073.4 与
2148.8 ms（保护切在 `test_ui_docks` 里的那两次运行不打印用例行）；因为离屏窗口现
在一启动就开始绘制，而这个用例只有自己那一帧落在自己的等待窗口内，才会为这一帧付
出耗时。它的两个同组用例变化方式相同
（`test_present_application_shell_starts_and_closes` before 1970.8 到 2352.7
ms，after 1852.8 到 2082.7 ms； `test_exit_after_bounds_the_live_shell` before
1939.1 到 2288.0，after 1765.4 到 1980.9）：这就是 trio 那 1.65 s 里属于 cli 的
一半，变化出在子进程身上，不是 dev4 声称的一次削减。dev3 在
`TestProcessExitCodes` 里的那四个活窗口用例，已经不是 ui 这一对花时间的地方，因
为 `3b2033a` 把它们共享的子进程预启动了；四个用例在记录在案的那次运行里各读出
0.0 到 0.2 ms（0.1、0.0、0.0 与 0.2）。最重的 `test_ui_app` 用例是
`TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it`，
717.0 ms -- before 树上为 709.5 到 838.8 ms，交付的树上为 676.7 到 848.2 ms（那
份呈现正是 phase 9 拿来锁定 dev3 那两个用例的东西）。而 `test_cli_empty_session`
在记录在案的那次运行里的证据是 2368.9 ms，五次完成过的交付运行之间为 2298.1 到
2455.0 ms，对照 before 树上的 2785.5 到 2976.3 ms：三个进程内的控制器加一个活的
CLI 子进程，全都在绘制空帧，走的是这个进程缓存的那唯一一台设备；那 2368.9 ms 里
有 2359.4 ms 是类 fixture 而不是一个用例行，所以缓存适配器答复这一项是上表中第二
大的削减。[cache/tmp/p15_class_sums.txt]

契约 10.8 说归属方削减的是 setup 与子进程开销，而不是断言，所以候选项逐个点名并
实测。两个在 dev4 自己的文件里，一个属于 dev2：

* `GuiLinkageTest.test_present_application_shell_starts_and_closes`（记录在案的
  那次运行里 1895.0 ms，phase 13 那次里 1853.4 ms，那一轮六次完成运行之间为 1853
  到 2147 ms）与 `GuiLinkageTest.test_exit_after_bounds_the_live_shell`（1889.3
  ms，那六次之间为 1851 到 2884 ms），各自启动一个真实的 Qt 子进程。把两者合并
  成一个能同时回答两个问题的子进程，能省下约 1.9 s，而文件是 dev4 的；dev4 没有
  取这一项，因为那两个用例是对 shell 和它的退出码各做一次独立的活启动；把它们压
  成一个用例，属于一条池化裁定，应由 10.8 的归属方作出，而不是在交付时自行假设。
  契约 10.30 作出了那条裁定：拒绝。那 1.9 s 便维持为已买到；
* `RealAssetTest.test_drawn_real_nodes_render`（记录在案的那次运行里 1686.4 ms，
  另一次完成的运行里 1667.0 ms，phase 13 的记录里 1624.0 ms）是第一个在活的子进
  程里选中正式版资产节点的用例，行 4.2 的全部证据都由它给出，文件是 dev4 的。砍
  掉它就等于砍掉一个断言，而 10.8 不允许这样做；
* 每进程 1.15 s 的设备初始化（上面 phase 10 那次探针）属于 dev2 的 `get_device`
  路径。跨进程共享的设备池拿不到，所以那里唯一能动的地方是减少绘制进程，这和第一
  条的论证相同。

dev4 已经动过时钟：把需求映射的守卫移出 cli 层级，放进 `test_static_rules`，又把
原先应答状态动词与回复外层结构的那两个 `EnvelopeTest` 子进程，折进空会话线路对
话。所以 `test_cli_end_to_end` 在第 9 阶段那一轮最快的运行中实测 11964 ms，本页
记录的六次第 10 阶段运行里，最快一次也读到 13139 ms。这个套件此后未再改动过；与
此同时，六次跑完的第 13 阶段运行读数为 15781 到 18079 ms，本 worktree 两次跑完的
运行读数为 16683 与 17426 ms（第 9 阶段的数字是本页对那一轮的记录，那份日志已不
在 cache/ 之下，也没有重取；13139 ms 来自那次 36.12 s 的第 10 阶段运行，日志仍在
磁盘上）。折好之后的那条对话仍然应答二十九条回复，而不是被它替换掉的那六条，因此
省下的是进程开销，不是覆盖面。守卫耗时 0.45 s，不再像过去那样占掉 0.7 s 的 cli
时间（在 `test_static_rules` 里是 452 ms、37 条规则，本 worktree 另一次跑完的运
行里是 454 ms，六次第 13 阶段运行之间是 384 到 457 ms；相比之下，dev4 用同一个文
件记录的六次第 10 阶段运行是 331 到 348 ms）。原因在于守卫对每份源码只解析一次、
遍历每个函数体，而不是每条断言都重新解析一遍；类与装饰器的查找也按文件记忆化。新
增的五条 `LoadWitnessWiringTest` 规则在那 452 ms 中占 18.3 ms。套件反正都是池化
的：新起一个 CLI 子进程要 0.17 s，首帧 1.95 到 3.08 s（即上面引用的第 10 阶段探
针，此处没有重取），而新套件把整个实时对话留在一个子进程里。每个 GUI 子进程都设
置 `ATREEVIEWER_GUI_EXIT_AFTER_MS`，最多等待 15 s -- 这是契约 10.7 针对挂起子进
程的规定。退出码已列在上表中：没有任何已交付资产证据的运行取 `4`，在超时保护处停
下来的运行取 `3`。四次中止的第 13 阶段运行（46.33、46.41、48.11 与 49.58 s）、第
14 阶段 worktree 那次 45.86 s 的停止，还有本阶段的三次停止运行（改动前的
worktree 上是 47.29 s 与 45.36 s，交付的那棵上是 46.39 s），都是 `3` 的实时见证
读数：每一次都打印 `the budget was exceeded, this run fails` 和
`tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier`
，且没有任何用例失败。

`--full` 拿到的是什么：逐条列出这八个用例，附上每个用例实测的秒数（同样是那八行
-- `--full` 运行自己的记录表段把它们列为交付层级不予测量的用例，秒数取自这次运行
自己逐用例行打印的值）。下面的秒数取自为本页取的那次 54.12 s `--full` 运行，即
`2026-12-21T05:45:28Z` 那一行记录表：开始时见证读数 1.66x、运行结束时 1.53x，
1198 pass / 0 fail / 0 error / 0 skip，退出 0。它为这八个用例打印 0.25 / 2.02 /
1.87 / 5.77 / 0.00 / 1.06 / 0.00 / 0.73 s，用例时间合计 11.69 s
[cache/tmp/f_final.txt]。本清单此前所载的行中有三行，连同它们锁定的断言一起消失
了 -- `RealAssetTest.test_other_tiers_load`（它曾在进程内解码 A、B 与 C，比较实
例、节点与表示的计数），以及那两个 `UnboundedCacheControlTest` 用例。如今
`test_gates_wired.WholeTreeNamingGateTest` 与
`test_material_columns.ElementRangesColumnTest` 取而代之，成为 --full 层级的那八
个：`TierSweepTest` 通过实时 CLI 会话加载全部四个层级，把 `info` 与 `nodes` 交叉
核对，在 `nodes 24` 的清单里选中一个叶节点，再绘制这个资产自己的 `node draw all`
点名的第一个节点；绘制之前，先核对这个动词交回的节点数与它声称的计数一致（那次
运行中 176.9 ms；它为 A、B、C 与 D 实测的加载分别是 61.4、61.1、20.1 与 12.4
ms，覆盖已退役烘焙的 1237、843、639 与 167 个表示，覆盖面分别是 0.04327、
0.03687、0.05994 与 0.05652。为本页在 2026-12-21 取的那次 `--full` 运行，加载
1231、837、639 与 167 行分别应答 57.8、60.7、14.2 与 10.0 ms；每棵树的节点中分别
有 2361、1577、1238 与 294 个存储几何，一个 128 px 帧上的覆盖面为 0.04492、
0.04816、0.05157 与 0.05194）。在本次 wave 之前，这个用例绘制的是自己清单的第一
行，而那个前提来自已退役的格式：`nodes 1` 在任何容器上都应答节点 0；在格式 5
上，节点 0 携带每棵树末尾那条粗糙代理行，存 0 个顶点和 0 个体素，之后什么都不绘
制 -- 四个层级都返回 0.00000 覆盖面，那次运行打印
`tier A frame covered 0.00000 of the frame, expected more than 0.00100 of geometry`
。叶节点确实存储几何，但一个叶节点只是一个分支的表面，不是整个资产：层级 A 的叶
节点 11 覆盖同一帧的 0.00012，层级 D 的叶节点 8 覆盖 0.00067，两者都低于扫描给一
帧设的 0.001 下限 -- 所以这一帧现在改为绘制全资产动词点名的第一个承载几何的节
点； `FullSelectionPressureTest` 在已交付的 1 GiB 缓存预算下选中层级 A 的全部
2367 个节点，这在今天会以一次明确的拒绝收场：拒绝时存活 978.9 MiB、160 次逐出，
点名的是 15 号表示（这个用例的五次运行把施压帧打印在 4.37 到 5.54 s，打印
`select 2367 nodes in 0.04 s`，覆盖面经 193 次上传回升到 0.05782）。记录在案的那
次运行打印存活 1009.5 MiB 与 354 次逐出，随后证明会话仍在绘制（10351.2 ms，其中
这次运行把施压帧本身打印为 9.63 s，覆盖面经 421 次上传回升到 0.05232）；
`FullSelectionEvictionTest` 在 2 MiB 上限下选中层级 D 的全部 296 个节点，并在清
除之后断言逐出计数器与渐变（本 worktree：选择 0.00 s、帧 1.88 到 2.14 s，296 次
上传、295 次逐出、退役 824.1 MiB，施压帧覆盖 0.09528；记录在案的那次运行打印
3088.1 ms、选择 0.00 s 与帧 3.06 s，291 次上传、290 次逐出、退役 900.5 MiB，施压
帧覆盖 0.07092）；`EvictionChurnSurvivalTest` 在 256 KiB 上限下把 24 个节点窗口
轮转 12 帧（那次运行 2969.6 ms，打印
`churn survived: 12 frames in 2.96 s, 0 refusals, 288 uploads, 287 evictions and 911.5 MiB retired`
；本 worktree 的用例打印 2081.1 ms 与
`churn survived: 12 frames in 2.08 s, 0 refusals, 288 uploads, 287 evictions, 665.0 MiB retired, 1 entries / 0.3 MiB live`
，没有拒绝，子进程以 0 退出）。本条目此前所载的反向验证用例消失了：
`UnboundedCacheControlTest` 证明不受上限约束的缓存会增长且从不退役，但它靠点名那
些恰好携带烘焙字节的叶节点行来证明，所以随这些行一同退役。无界行为如今只剩
`GeometryBudgetContractTest.test_the_environment_override_is_bytes_and_a_negative_value_unbounds`
对设置本身的那条断言。本清单剩下的部分意味着“昂贵的层级”，而不是“更深的断言”。
交付的默认运行提出的每条论断，它自己的守卫都能证明：三次全选扫描留在 `--full`
里，因为 50 s 超时保护没有余量容纳它们的秒数（在上面引用的那次运行中是 5.77 s、
2.02 s 与 1.87 s）；默认层级保留 `TightBudgetPressureTest`，它现在在 4 MiB 上限
下对头部节点断言边界本身 -- `stats` 回复携带环境设定的上限，计到一次上传，那一帧
也确实绘制了 -- 在记录在案的默认运行中，它占压力套件 1549 ms 里的 1212.0 ms。在
那个 41.42 s 的交付运行里（本页过去引用的就是那次），这个类占 1571.7 ms 套件中的
1229.2 ms；它的三个逐出用例，则随它们绘制的那组叶节点行一起消失了。默认层级的 8
次跳过恰好就是只有 `--full` 才测量的那 8 个用例，且没有一个源于资产缺口或同组用
例尚未完成的部分 -- 每条说明都点名自己等待的工作（
`the churn control is part of the --full tier, 12 frames under a 256 KiB ceiling`
、
`selecting every node of tier D under a 2 MiB ceiling costs a couple of seconds in the tier, see the module docstring`
和
`the whole tier A sweep is the --full tier, the tight budget case covers it by proxy`
对应那三个 `test_cli_vram_pressure` 扫描；
`the tier sweep is the --full tier, the default run answers on tier D` 对应
`TierSweepTest`；
`10.8: the whole tree scan costs 3.3 s, so it runs under --full only` 出现三次，
对应 `test_gates_wired.WholeTreeNamingGateTest`；
`10.8: decoding asset A costs 1.20 s and the default run answers on tier D` 对应
`test_material_columns.ElementRangesColumnTest.test_asset_A_columns_agree`），
而 `--full` 把八个全部跑完，0 次跳过。`--quick` 从不读取已交付的资产。套件都是朴
素的 `unittest`，任何地方都不使用 pytest（`tests/test_static_checks.py` 一旦发现
pytest 就让构建失败）。

在第 8 阶段之前就存在的像素套件里，缺 GPU 驱动或缺适配器算失败，绝不是跳过：
`harness.require_gpu` 抛出异常，像素套件报告这台机器产不出这份证据。
`tests/test_cli_empty_session.py` 是第 8 阶段派发要求的那个例外：它的两个绘制类
在 `setUpClass` 里调用 `harness.gpu_adapter_present()`，枚举不到适配器时就抛出
`SkipTest`，点名这个辅助函数与契约 9.4。在没有 GPU 的机器上，这个套件 31 个用例
里有 16 个不运行；十二个 `EmptySessionPostureTest` 用例与三个
`FrameReplyDisclosureTest` 用例却在任何地方都能跑（精确的数据拒绝、既不构建渲染
器也不触及任何设备的那次拒绝、无适配器时在两道帧门禁上的一行拒绝、进行中的应答、
不改变任何事的非有限相机参数、已采纳的异步加载与失败的异步加载、一次拒绝恰好造成
一个错误、空会话的相机移动、状态动词、渐变常量、错误尺寸与不完整行的错误，以及三
行对着打桩渲染器绘制的披露行）。两种策略彼此不一致，而 dev4 并不拥有契约 9.4。本
页取数的这台机器能枚举到一个适配器，31 个用例全部运行，套件不报告任何跳过。未加
载任何资产时退出码为 0，证明这一点的是 `EnvelopeTest.test_ping_and_preload`，这
条用例不需要设备。一条断言若需要另一个归属方尚未落地的契约成员，就保留完整的用例
主体，经由 `harness.skip_blocked` 抛出 `unittest.SkipTest`，并在受阻表里点名归属
方、契约章节，以及本次运行自己的探针查到的状态。

单个套件与独立规则：

```
python -m unittest tests.test_cli_end_to_end -v
QT_QPA_PLATFORM=offscreen python -m unittest -v \
    tests.test_cli_end_to_end.GuiLinkageTest      # the live offscreen window suite
python -m tests.selftest --suite format --quiet
python tools/check_ascii.py
python tools/check_py310.py
```

## 合成资产

`tests/fixtures/synth_atree.py` 是一个字节精确的写入器，写的正是契约第 2 节描述
的那个格式；`tests/fixtures/synth_assets.py` 构建那些现成用例。生成器覆盖的是已
交付资产覆盖不到的内容：三种材质、切线、顶点颜色、四组 UV、一条局部空间的多级体
素链、装配空间 BVH 代理、各向异性且非单位化的实例变换、多段材质范围、非平凡的 uv
偏置与缩放、跨越 19 位符号边界的砖块掩码，以及全部 64 种 blockMax 组合。输出只
有几 KB，每个文件都由写入器自己读回并校验。

| 资产 | 字节 | 实例 | 节点 | 表示 | 砖块 | 体素 | 顶点 | 三角 | 范围 | 材质 | UV 组 | 切线 | 颜色 |
|-------|-------|-----------|-------|----------|--------|--------|-------|------|--------|-----------|---------|----------|--------|
| `default_raw` | 7860 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `default_lz4` | 6323 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `torture_raw` | 7436 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |
| `torture_lz4` | 5944 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |

`torture_*` 每种 blockMax 组合各携带一个砖块，`default_*` 携带的属性矩阵更宽。
`tests/test_format_synthetic.py` 把这两类资产与 `atreeviewer/cli/_fallback.py`
交叉读取。那个文件只是测试用的格式独立判定基准，不是随包发布的代码路径：它自己的
文档字符串就这么写 -- 只有 `atreeviewer.core` 完全无法导入时，CLI 才会触及它；
`stats` 无论如何都报告实时的后端。它有意复制 dev1 的 `ARRAY_NAMES` 与元素尺寸。
`tests/test_cli_end_to_end.FallbackParityTest` 则在一个真实容器上比较两个读取
器，比的是数值而不是形状：全部十一组数组的每个元素、采样砖块的砖块原点、
blockMax、计数、占用掩码与体素偏移、解码后的材质名称块，以及一个体素表示解码出的
位置、索引、逐砖块材质、尺寸与 lod error（法线与颜色在一个存储字节的容差之内）。

## 测试强制执行的仓库规则

* 除 `README.md` 与 `docs/` 下的中文文档外，每个文本文件都必须是纯 ASCII，由
  `tools/check_ascii.py` 逐字节检查；
* 每个模块在 Python 3.10 上都能解析通过，不使用 3.11 及更高版本才有的库条目
  （`tools/check_py310.py`）；
* 每个模块都有 `from __future__ import annotations`；
* `atreeviewer/**` 不得导入 `tools/**` 下的任何东西，自检也不得启动
  `tools/visual_acceptance.py`。这两条规则把验收工具留在外部观察者的位置：它既不
  是产品的依赖，也不被那次通过的运行依赖
  （`test_the_product_does_not_reach_the_tools_directory`、
  `test_the_selftest_does_not_launch_the_visual_acceptance_tool`）；
* 可以导入 Qt 的，只有 `tests/test_static_checks.py` 里 `QT_ALLOWED_FILES` 列出
  的那些文件：`atreeviewer/ui/` 下的模块、`atreeviewer/app.py`、
  `tests/test_ui_*`，还有 `tools/visual_acceptance.py`。最后这条条目写明了自己的
  用途：这个工具要打开一个真实桌面窗口去截取渲染器的画面，那扇窗口里的 Qt 正是它
  的职责所在。白名单按文件生效，每个条目必须声明一种用途。`atreeviewer/cli`、
  `atreeviewer/core` 与 `atreeviewer/render` 都在扫描范围内，那里新增的任何导入
  都会让本次运行失败（`test_qt_only_in_ui_layer`）；
* 测试代码不得导入 pytest，测试框架是 `unittest`（`test_no_pytest`）；
* `.wgsl` 源码位于 `atreeviewer/render/shaders` 下
  （`test_shaders_live_in_render`）；
* 交付的任何文件里都不写绝对机器路径；
* 交付层级里的任何秒数，只要没有负载见证读数交代测量时机器的状况，就不写入；见证
  读数则从不缩放、替换或否决任何秒数。超时保护、退出码与用例主体都由
  `LoadWitnessWiringTest` 按这条规则锁定：缺见证读数的层级直接拒绝，而不是默认成
  一个安静的 1.0（契约 10.30，见 [负载见证](#the-load-witness) 一节）；
* 仓库根目录只保留契约第 1 节允许的五个文件。

有两条规则之所以存在，是因为曾有分支合并进来时把它们破坏了（契约 10.5 与
10.9）：

* 探测另一个归属方尚未交付的契约成员时，按身份探测，绝不按真值性探测
  （`harness.resolve_member`）。所以冻结 dataclass 字段就算默认值是 `0.0`、
  `False` 或 `""`，也算存在；自检打印的未交付项表必须和这个实时探针一致
  （`MemberProbeTest.test_the_pending_table_matches_the_probe`）；
* 每条 `BLOCKED` 跳过理由都内插同一函数刚探测到的一个值，因此点名的是真正绑定的
  渲染器或表，不会沦为一句写死的旧结论、在合并之后继续存在
  （`test_blocked_skips_quote_a_live_probe`）；
* `CliProcess.send` 以 `ok/cmd/data/ms/err` 外层结构作答，因此测试只能拿 `send`
  返回的值去索引那五个键。每个载荷字段（`applied`、`readback`、 `wired`、
  `items`、`pixels`）都经由 `harness.assert_ok` 或 `self.ok` 取出来；命令拒绝
  时，用回复自身的 `err` 文本当失败原因，而不是对只存在于 `data` 内部的键抛
  `KeyError`。这条规则如今由机器检查
  （`test_cli_replies_are_read_at_their_own_level`）：检查按函数收集测试里绑定到
  `send()` 结果的每个名字，只要有人用五个外层键之外的东西对它取下标，静态套件就
  失败。套件里每个模块只解析一次语法树并复用，所以整个 37 条规则的套件保持在
  0.46 s 之内（记录在案的那次运行）。

`tests/test_static_rules.py` 是第二个静态套件：它用 `ast` 和文本两种读法去读需求
映射表、CLI 语法、验收工具、自检自身的接线以及本 README，绝不导入测试模块、绝不
启动子进程、绝不打开 GPU，所以它在三个层级里都运行，耗时 0.43 到 0.46 s（记录在
案的默认运行是 452 ms，本 worktree 另一次跑完的运行是 454 ms，就算带着 6.22x 见
证读数也只有 434 ms）；相比之下，cache/ 下还在记录的那九次第 8 阶段与第 10 阶段
运行里，同一文件耗时 331 到 348 ms。它的一半规则在执行契约 10.21：每个编号的需求
保有一行；没有一个动词留在映射之外；每个引用到的测试与帧都还在用；每个缺口都写明
人工给出的理由，而不是留空不提；本 README 逐行镜像这张映射表。本页上文那张命令表
同样受这条纪律约束：它按序镜像 `atreeviewer/cli/protocol.py` 的每一个动词，两边的
动词对不上、或者顺序对不上，运行就失败（`ManualVerbTableTest`）。另一半执行的是
10.21 中关于归属的那部分：需求全集只由 `cli/protocol.py` 定义；冻结的成员副本不
得增长；材质与降级 LOD 的答复从各自的归属方读取。外加第 8 阶段的动词姿态：只有帧
动词可以在什么都没加载时作答；帧动词由帧会话守卫，而不是由资源守卫；数据拒绝保留
自己的精确文本；第一次帧请求之前不碰任何设备；GUI 与 CLI 共用同一个帧入口；
1280x800 的渐变数字属于契约；空会话的证据放在裁定指定的套件里
（`EmptySessionFrameRuleTest`，七条规则）。第 14 阶段补上契约 10.30 的接线那一半
（`LoadWitnessWiringTest`，当时五条规则）：见证读数在运行报告或发现任何东西之前
采样；调用 `record_tier` 时带着见证读数，缺见证读数的层级直接拒绝；打印出的层级
行同时点名见证读数与这次运行实际生效的超时保护；`load_witness` 不读任何环境、不
读任何进程列表，还守住自己 0.30 s 的上限；至于当时随包发布的 45 s 超时保护、120
s 的 `--full` 超时保护、五个退出码和那次拒绝经过的 `budget.exceeded()` 调用，如
今随包发布的仍是它们。本阶段把这个类从五条规则扩到十条，又新增
`Phase15CostRuleTest` 四条：运行在两端各采样一次机器状况，并说明每个读数对应哪一
个时刻；成对的措辞同时点名两个时刻；记录的调用点与退出码 3 的拒绝都写明这一对；
末尾那次采样绝不能替运行换来更多时间（没有 `--budget` 默认值、没有超时保护抛出、
没有重试）；只缺末尾采样的记录，有专门的用例和专门的数字；记录仍要带着开头的见证
读数，缺了它照样拒绝；见证类共享两次采样而不是七次；适配器探针只记住一个肯定答
复；裁剪没删掉任何用例，也没削弱任何东西；转发参数的用例转发的是套件过滤器，而不
是完整清单。在本 worktree 上，`--suite static` 打印
`test_static_checks 2132 ms 18 pass`、`test_static_rules 480 ms 46 pass` 和
`TOTAL 69 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.33s of the 45s budget`
-- 64 条规则加上 `steps` 的五行；带过滤的运行拿不到层级行，这一拒绝清晰可见，见
[cache/tmp/p15_static_gate.txt]。换到 wave A worktree、确认已交付资产在场，再重
取一次，同一过滤器打印 `test_static_checks 2102 ms 18 pass`、
`test_static_rules 515 ms 53 pass` 和
`TOTAL 76 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.22s of the 45s budget`
-- 71 条规则加上 `steps` 的五行，见 [cache/tmp/p16_static_pair.txt]；多出的那七
条规则来自 `FrameEvidenceGateTest`，而 cache/tmp/p16_negprobe.txt 那份破坏并恢复
的记录显示，这七条规则各自都能在针对自己的那次破坏发生时失败。

## 已知限制

CLI 里再也没有东西在等待兄弟契约：自检打印的欠账表里，全部八个契约成员都读到
RESOLVED，受阻表则是空的。`material <i> double_sided <on|off>` 如今端到端地断言
那次接受的写入：运行返回 `applied`，`readback is True`，`material list` 的那一行
先变 `True` 再变 `False`，外加一帧仍画出至少 0.002 覆盖面 -- 而这条断言曾经测的
是受阻时的拒绝。`python -m atreeviewer --exit-after MS` 已经落地，原本点名它的受
阻行随之消失，默认自检报告零条受阻断言。剩下的都在 dev4 负责的文件之外。

* **叶片的 alpha cutout 没有被这次的 MSAA 软化，叶缘锯齿仍在。** 4 个采样软化的是由三角形
  覆盖决定的边缘 -- 盒子轮廓与网格剪影 -- 而叶片的边缘由着色器里的 `discard` 决定：被丢弃
  的片元对这一像素的四个采样一个都不写，三处管线的 `alpha_to_coverage_enabled` 又恒为
  `False`，所以裁出来的洞照旧是硬边。原因与两条后续方向记在契约 10.98，那一节还点名了一条
  规矩：守住这个缺口的用例断言的是叶缘**没有**被软化，把它写成"已抗锯齿"就是违约。看画面
  时要把这两类边缘分开 -- 斜边干净了，叶缘没有。这一条归 dev2 的渲染侧，不在 dev4 的文件里。

* `tests/test_ui_app.py` 在本 worktree 已经退役，所以这条要点当初要报告的那唯一
  一条时间敏感断言，如今在任何层级都不再运行：
  `TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it`。
  这个用例自己的证据行解释了机制：解码期间驱动一个 10 ms 的 `QTimer`，并要求在加
  载仍在进行时就送达 `window_ms // 10 - 2` 次回调 -- 也就是说，一个 93 ms 的窗口
  必须在至多 9 次 tick 里交付 7 次。第 8 阶段之前的八次默认运行里，有两次失败恰
  好就落在这上面（`FAIL 598.4` 配 "window 93.4 ms, 6 ticks inside (expected ~9),
  3 after"，`FAIL 473.8` 配 "window 91.6 ms, 6 ticks inside"）；同一时期
  `python -m tests.selftest --suite test_ui_app` 四次运行全部通过。整个这一阶
  段，八次走到这一行的运行里这个用例都打印 PASS：五次完成的交付运行分别是
  `676.7`、`717.0`（留档的那一行）、`799.2`、`808.7` 与 `848.2` ms；改动前
  worktree 那次 45.36 s 的运行是 `709.5` ms；另外两次是窄层级 -- 33.07 s 的
  `--quick` 运行里是 `681.8` ms（总体 768 pass、0 fail、13 skip），62.95 s 的
  `--full` 运行里是 `730.6` ms（793 pass、0 fail、0 skip）。`test_ui_app` 套件自
  己在那十二次运行里都报告 `75 pass 0 fail 0 error 0 skip`，连那两次在
  `test_ui_docks` 内部由超时保护切断的运行也算在内 -- 这两次先跑完了本套件，打印
  `suite test_ui_app 6596 ms 75 pass` 与 `6685 ms 75 pass`，却没等到用例表
  [cache/tmp/p15_stop_suites.txt, and the `suite test_ui_app` line of each
  `cache/tmp/p15_tier*.txt`, `p15_quick.txt`, `p15_full.txt`]。第 14 阶段对同一
  用例的读数是：两次完成运行里 682.0 与 722.9 ms，35.29 s 的 `--quick` 运行里
  720.8 ms，66.22 s 的 `--full` 运行里 957.7 ms，6.22x 见证读数下 773.0 ms。那一
  阶段 45.26 s 的停止在 6663 ms 处跑完了本套件，45.86 s 与 46.46 s 的两次停止则
  从未到达汇总。所以这里点名的是风险，背后是十二次套件全部通过的观察，而不是某次
  观察到的失败。窗口本身从未重新计时过；上面的散布 -- 同一份代码 676.7 到 848.2
  ms -- 正是一个 10 ms 的 `QTimer` 在这台桌面上量到的位移大小。丢掉的 tick 出自
  控制器解码线程运行期间的 GIL 调度；窗口越长，丢掉一次 tick 的机会就越多，所以
  固定的两次容差无法在任意解码时长下成立。这个文件是被删掉的，不是被修好的。上面
  这些测量记录，是 dev3 若想重新启用就得依据的东西；dev4 没有改过这个文件。

* `tests/test_ui_docks.py` 不再有时好时坏的用例，本页也撤下了此前报告的那一个：
  `TestHudReadoutMask.test_the_band_covers_the_ink_the_readout_actually_paints`
  统计过离屏 `host.grab()` 读数带内的强调色像素；为第 10 阶段页面取的四次默认运
  行里，有一次一个都没抓回来，于是这个用例打印
  `AssertionError: 0 not greater than 40 : nothing was printed where the readout should be`
  ，用时 11.5 ms。契约 10.26 把确定性的绘制派发出去，dev3 在 `c95dff5` 交付、合
  并为 `b8101e0`：这个用例现在通过套件的 `_painted` 辅助函数自己构建图像，
  fixture 取 `pumps=0`，设定读数与统计像素之间不再有任何事件循环轮次，于是
  `TestHudReadoutMask` 报告套件全部通过。本阶段有十次运行走到了这个用例，每次都
  打印 PASS -- 留档的那次是 13.3 ms，其余九次 13.9 到 16.4 ms（改动前 worktree
  三次完成的运行是 13.9、14.0 与 15.6 ms；四次完成的交付运行是 14.1、14.4、15.9
  与 16.0 ms；`--quick` 是 15.4 ms；`--full` 是 16.4 ms）。同样这十次运行里，
  `test_ui_docks` 报告 `167 pass 0 fail 0 error 0 skip`：八次完成的层级运行里，
  套件计时落在 3234 到 3812 ms 之间，`--quick` 里 3482 ms，`--full` 里 4189 ms
  [the `suite test_ui_docks` line of each `cache/tmp/p15_tier*.txt`,
  `p15_quick.txt`, `p15_full.txt`]。本阶段有两次运行完全没打印 ui_docks 行：改动
  前 worktree 47.29 s 的停止，以及交付树 46.39 s 的停止，两次的超时保护都在
  `test_ui_docks` *内部* 触发。这正是第 14 阶段日志只能部分呈现的那一行：45.86 s
  与 46.46 s 的两次停止在 `test_ui_app` 内部由超时保护切断，从未跑到本套件；
  45.26 s 的停止终结在 `test_ui_docks` 里，没有打印它的汇总行。同一用例在第 14
  阶段的读数 -- 两次完成的默认运行里 14.3 到 21.0 ms，`--quick` 与 `--full` 里，
  加上 6.22x 见证读数下的 15.0 ms -- 都留在那份 worktree 的日志里。10.28 取而代
  之记录的是一条性质，而不是一处缺陷：模块自带的 `TIME_BUDGET_S` 门禁现在定为
  3.8 s，且对争用敏感，所以从一台繁忙机器上读到的交付层级计时，反映的是机器；上
  面那个运行块携带的正是这些读数 -- 而那道门禁属于模块自己的入口，不属于层级行。
  所以 `--full` 运行的 `test_ui_docks` 计时 4189 ms 高于 3.8 s，却照样打印
  `167 pass 0 fail 0 error 0 skip`，运行也以 0 退出。要从运行自己的输出说明一组
  秒数在开头与结尾各描述哪台机器，靠的是契约 10.31 的见证读数：留档的那次说
  `1.19x stall at the start and 1.02x when the run ended ... the machine stayed inside the band`
  ；在这个套件里被超时保护切断的那次，说的则是机器变得更忙了。

* 第 9 阶段关闭了第 8 阶段派给 dev3 的那个条目。`tests/test_ui_app.py` 里那两个
  曾在每个层级都失败的用例 --
  `TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` 与
  `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` -- 如
  今锁定的是窗口化姿态：一帧呈现的渐变、
  `frame_source() == "render_to_target"`、单一已稳定、欠账与未满足的值；而不是从
  前那次拒绝打印的状态提示。当初那些 `self.probe_ok` 属性错误，把本来容忍的
  rendercanvas 退出噪声变成了三个 `--full` 错误；它们已经让位给纯函数式的
  `_exit_noise_findings` 辅助函数，`TestExitNoiseClassifier` 则故意拿子进程输出
  喂给它 -- 契约 10.23 所要求的容忍分支就该是这个样子。那个文件已退役，两个类随
  之，所以本页仍能指认的姿态如今位于 `tests/test_ui_docks.py`：那里的用例从实时
  标签页应答 `tab.frame_source() == "render_to_target"`
  （`tests/test_ui_docks.py:2521` 与 `:9741`），并断言空闲时的拒绝应答是 `""`
  （`:2449`）。`tests/test_ui_docks.py` 断言同样的渐变形状 -- 这个文件自己的双重
  绘制在第 0 行画出顶部颜色、在最后一行画出底部颜色，标签页据此校验 -- 而不是描
  述一个未绘制的视口，所以本页记载的那条过期说明也一并撤下。真实帧的字节不在那里
  断言；这一点由 `test_render_channels` 与 10.38 的模型负责。

* `tools/visual_acceptance.py` 不再对缺陷设门禁。契约 10.25 把 HUD 的帧时间行排
  除在像素比较之外，`tools/pixel_baseline/01_empty_viewport.png` 也已针对渐变帧
  重新录制。`python tools/visual_acceptance.py --out cache/va_dev4_main` 在本工
  作树是一次完整的真实窗口运行，不涉及任何离屏标志，打印
  `shots 48 ok / 0 failed / 0 blocked, steps missing 0, checks failed 0, 30.1 s of 55.0 s, exit 0`
  ，并带有
  `baseline compare: 4 compared, 0 drifted or errored, 0 with no archive`；
  `01_empty_viewport` 的比较本身读作
  `mean_abs 0.000 of 0.5, shifted 0.000% of 0.200%, 2693982 px`，另有
  `frame-time row [2014, 15, 2240, 48] excluded: 7458 px of 2701440 (0.2761%)`
  。空会话不只是画出来，也是陈述出来的：清单携带
  `empty_window.status_bar == "no asset loaded - use File > Load atree, or drop an .atree file here"`
  ，窗口 1280x800、设备像素比 1.75；
  `empty_viewport_gradient.state == "gradient"`，在 1280x800、760x520 与
  1040x700 的三次回读里 `waiting_on` 与 `reason` 都为空（呈现发生在请求 1/1、
  2/2、3/3 之后）-- 需求 4.3 与契约 10.22，正是落在随包发布的窗口产出的这同一批
  像素上。

* 交付层级要连同它自己的运行一起报告，而不是只挑对自己有利的那些。本阶段取了十
  次。交付 worktree 的五次完成运行实测 41.26、41.42、42.52、43.56 与 43.74 s；对
  照契约 10.8 的 45 s 超时保护，每次都是 786 pass / 0 fail / 0 error / 7 skip（0
  blocked），退出都是 0；负载见证的读数对分别是 1.19x -> 1.02x、1.07x ->
  1.03x、 1.08x -> 1.76x、1.03x -> 1.02x 与 1.04x -> 1.03x。交付 worktree 另有一
  次停在 46.39 s，败在超时保护，用的是一对 1.32x -> 1.67x，退出 3，没有失败用
  例，层级也拒绝记录。本阶段为 cli 比较取了四次改动前 worktree 的运行：44.23 与
  45.00 s 两次完成（775 pass，退出 0），45.36 与 47.29 s 两次停止（退出 3，其中
  一次测到了全部 775 个用例）；每一次都带一个开头采样，是 1.03x、1.04x、1.19x 或
  1.41x，结尾采样则一个都没有，因为那份代码不取。这种混合是本阶段的发现，不是能
  靠取平均抹平的问题：那一次停止是成对读数越出了区间的，正是任务书要求能与
  worktree 回归区分开的那种情形；另一次完成运行的结尾采样越出了区间 -- 42.52 s，
  1.08x -> 1.76x，层级已记录，超时保护也得到遵守 -- 它是同一种情况从另一侧看到
  的样子：层级在自己时钟内跑完，机器却在它运行期间变得更忙。这一行取代的第 14 阶
  段记录，是那份 worktree 的历史，每次运行只有一个采样：两次完成运行是 41.73 与
  42.80 s、见证读数 1.05x 与 1.06x；三次停止是 45.26、45.86 与 46.46 s、见证读数
  1.75x、1.07x 与 1.04x；另有一次 `--budget 180` 探针在 6.22x 下跑了 156.40 s
  完成，退出 1 并丢了四个子进程用例。其中两次停止落在安静区间的宽度之内；上面那
  一节陈述的极限，依据的正是那些日志，而不是某个模型。本页此前记载的第 13 阶段记
  录 -- 六次完成运行是 40.72、 41.05、42.17、43.55、44.06 与 44.91 s（每次 763
  pass / 0 fail / 0 error / 7 skip），四次停止是 46.33、46.41、48.11 与 49.58
  s，每次都以 3 退出、层级拒绝记录 -- 取于任何运行会陈述自身状况之前，仍是那份
  worktree 的历史。契约 10.29 把见证读数之前的 worktree 记为 37.07 到 39.02 s，
  机器上没有跑别的东西；契约 10.30 记录的一次加载运行是 45.77 s。本页引用的这条
  41.26 s 记录 -- 即 `2026-11-30T16:40:41Z` 的记录表条目，dev4 取的最后一次完成
  的交付运行 -- 比负责人的安静区间高出 2.24 到 4.19 s，又没有上调预算的加载运行
  低 4.51 s。本页把这个差额称作它测到的负载，而不是 worktree 的回归；数字旁边那
  一对 1.19x -> 1.02x，正是让这一论断可供核查、而不只是被人断言的东西：五次完成
  的交付运行跨 41.26 到 43.74 s，结尾读数是 1.02x 到 1.76x，所以散布出在机器上，
  不在某个用例。这也是为什么仅静态那一组在第 14 阶段 1.75x 的那次运行里对照 3 s
  份额读到 3.88 s，同样那两个文件在留档的那次运行里却只读到 2.54 s。留档的那次运
  行里，六个分组有五个落在自己份额之内（core 4 s 中 3.50、render 4 s 中 2.94、
  ui 11 s 中 9.06、 static 3 s 中 2.54、steps 3 s 中 1.56）；dev4 自己的 cli 三
  个套件则没有：留档的那次是 20 s 中 21.34 s，其余四次完成的交付运行是 20.83 到
  22.47 s，超时保护停掉的那次是 23.79 s，改动前 worktree 的对照是 22.81 到 23.97
  s，6.22x 见证读数下则是 133.30 s。第 8 阶段的记录则有两组超出（ui 16 s 中
  17.39 s，cli 16 s 中 17.54 到 17.96 s）。本分支 wave A 留档的那次运行 --
  `2026-11-30T17:57:02Z`， 41.60 s，成对 1.04x -> 1.52x -- 读数与上面不同，必须
  照实测陈述出来，不能折进上面那句话：cli 三个套件在本 worktree 落在份额之内，20
  s 中 14889 + 2301 + 1551 = 18741 ms；落不进去的那一组现在换成了 static，3 s
  中 2528 + 571 = 3099 ms。这项超出是 `test_static_checks` 的 2528 ms，不是那七
  条新规则：同一次运行的 `test_static_rules` 行读作 571 ms，同一层级的改动前
  worktree 运行读作 566 ms；仅那两个文件就打印 2090 + 515 = 2569 ms，落在份额之
  内 [cache/tmp/p16_static_pair.txt]。留档那次运行的其余分组是 core 4 s 中 97 +
  2342 + 1621 + 124 = 4184 ms、render 4 s 中 1433 + 1424 + 332 = 3189 ms、ui 11
  s 中 6571 + 4029 = 10600 ms、steps 3 s 中 1545 ms
  [cache/tmp/p16_tier_final.txt]。四次运行把 wave A worktree 的三个套件放在
  18.61、 18.62、18.74 与 19.51 s，而同一份 worktree 上基线控制器的那一次运行是
  18.92 s。可见两件事同时成立，而这两件都不是本分支能声称的节省：接口 3 没有挪动
  cli 三个套件；三个套件与负责人在合并 worktree 测得的 20.83 s 之间的距离，属于
  这台桌面和合并后的基线，不属于 dev4 在这里改动的任何东西。接口 3 确实挪动了交
  互式帧，而那本是 cli 三个套件从不花费的数字 [cache/tmp/p16_probe2.txt]。历史仍
  然重要：九次第 8 阶段的默认运行实测 43.05、44.31、44.67、44.95、44.99、
  45.08、45.20、45.51 与 45.66 s，其中四次越过超时保护 -- 四次都如实报告：45.08
  s 那次打印
  `BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`
  ，没跑那个套件，以 3 退出并拒绝记录层级；45.20 s 与 45.51 s 那两次先把每个用
  例打印完，再打印 `the budget was exceeded, this run fails` 和
  `tiers: default not recorded`；45.66 s 那次呈现的还是修复前 `steps demo` 的形
  状（`ReplyError: no reply to 'render 64 64 ...' within 0.6s`），让它消失的是
  demo 子进程自己的 `DEMO_CHILD_BUDGET_S`。需求 8.2 要求 60 s 以内，本轮每次默认
  运行要么达标，要么更窄的超时保护会在 60 s 之前把它停掉 -- 47.29 s 那次停止距
  60 s 还差 12.71 s，最差的那次完成运行（43.74 s）还差 16.26 s，正是上面那一段算
  出的两个数。剩下的疑问已不是接下来哪个分组会长过自己的数字，因为 cli 三个套件
  在这台机器上已经长过了。第 15 阶段相比第 14 阶段的改变是：读者如今能从运行自己
  的输出看出，这些秒数有多少属于 worktree、有多少属于桌面，而且运行的每一端都看
  得出，不只开头。46.39 s 那次停止打印
  `1.32x -> 1.67x ... this machine got busier while the run was going`，42.52 s
  那次在自己的时钟之内跑完，打印同一句话，结尾采样是 1.76x。区分一次停止与一次完
  成的，如今是这一对采样，不再是总时长。
* 契约 10 在渲染侧冻结下来的每一项都已落地，也都经过实测，而不是跳过了事：
  `set_voxel_backend`、`set_debug_layers`（连同它的来源与选择）、`attach_target`
  与 `detach_target`，还有可迭代的 `MaterialTable` 反转。硬件与计算的轮廓彼此一
  致，六个叠加层各自都会改变这一帧，而 `render_to_target` 报告实测覆盖面，所以这
  些动词里没有一个还只是语法层面的覆盖面。
* 选中层级 A 的每个节点（1242 个表示之上的 2367 个节点），设备如今仍然拒绝，区别
  只是回一句写明的错误，而不是让进程直接死掉。对全部 2367 个节点 `select`，应答
  在 0.03 s 之内。`render 256 256` 回
  `geometry upload failed for representation 15: GPUValidationError: ... Not enough memory left.`
  ，进程内等了 6.68 s，套件驱动的子进程里等了 4.37 到 4.60 s。`stats` 显示随包
  发布的 1 GiB 预算已经生效：拒绝时逐出 160 次，1024 MiB 预算下存活 978.9 MiB、
  33 个条目，退役 2584.0 MiB。同一次套件运行也打印了会话在拒绝之后绘制的那一帧，
  覆盖面 0.05782、上传 193 次，而子进程仍然活着。更早的阶段引用同一次拒绝时给出
  的是 67 个条目之上退役 3.09 GB，已退役那次烘焙留下的 `--full` 运行则打印 354
  次逐出、存活 1009.5 MiB、421 次上传与回升覆盖面 0.05232；本 worktree 的
  `stats` 会打印退役字节数与条目计数，上面那两个数字就来自这里。这条边界限制的
  是 *缓存*，不是仍在进行的分配：驱动耗尽时，缓存停在自己的上限上完全合规，而途
  中退役掉的字节数已达上限的数倍。同一次运行里，层级 D 的逐出用例在 2 MiB 预算下
  退役 824.1 MiB，那份记录打印的则是 900.5 MiB，所以光靠逐出并不能把内存还回来。
  这件事交给 dev2，数字随附：
  `tests/test_cli_vram_pressure.FullSelectionPressureTest`。
* 字节预算与跨帧复用的相互作用，只有 dev2 能定论，所以探针把两半都按实测事实陈
  述。设 `ATREEVIEWER_GPU_CACHE_BYTES=-1`，再反复选中层级 D 的 8 个节点，几何数
  据全都来自缓存：三帧下来，计数器停在 `geometry_cache_hits` 16 对
  `geometry_uploads` 8、`geometry_cache_entries` 8、`geometry_evictions` 0，本次
  烘焙上存活 928000 字节（本页取数的那次 `--full` 运行，对同样的计数器打印
  5504720）。这些存活字节是逐条目记的：`1325399` 之后同一动作按缓冲集记，8 个摆放里
  只要有共享 payload 的，存活就不再等于 8 份字节，这一段属于改动之前。换到 4 MiB 上限，同样形状的选中报告 `geometry_cache_hits` 0，每一帧
  都要重新上传（本 worktree：三帧共 25 次上传、24 次逐出，每帧覆盖面 0.00163；单
  帧那一行读作 33 次上传、0 次命中、25 次逐出，存活 928000 字节、覆盖面
  0.05393；那次运行打印 48 次上传、43 次逐出、存活 3862784 字节）。同一上限下的
  逐出用例在一帧收尾时却是 1 entries、4.2 MiB 常驻，那里对照的数字是 5 entries、
  3.7 MiB。复用似乎在逐出开始的那一刻就彻底停下，而不是退化到一个常驻子集。所以
  压力套件只断言增长、边界与压力下的存活；复用这一点，只在预算无从干预的地方才断
  言，未来的修复便不会被硬性锁定在今天的行为上。
* 上限刻意收紧时，逐出本身从不让会话崩溃：到目前为止，没有任何一条路径给出退出码
  127，stderr 上也没有回溯。把一个真实资产的每个节点都 `select` 一遍，2 MiB 预
  算下应答照常，`stats` 报告非零的 `geometry_evictions` 与
  `geometry_evicted_bytes`，前后两帧也都正确。两个 `--full` 用例都在本次烘焙上重
  跑。层级 D 的全部 296 个节点在 2 MiB 上限下绘出这一帧，覆盖面 0.09528，共 296
  次上传、295 次逐出与退役 824.1 MiB，清除之后的那一帧是渐变
  （`FullSelectionEvictionTest`，施压帧 1.88 到 2.14 s；留档的那次运行实测 291
  个节点、0.07092、291 次上传、290 次逐出与退役 900.5 MiB，用时 3.02 s）。churn
  对照把 24 个节点的窗口在 256 KiB 上限下轮转 12 帧：288 次上传、287 次逐出与退
  役 665.0 MiB；一次拒绝都没有，子进程以 0 退出（`EvictionChurnSurvivalTest`，帧
  耗时 1.96 到 2.08 s，而那份记录打印的是 2.85 s 内退役 911.5 MiB）。那份已退役
  套件的头部为资产 A 引用过 25.9 GB（若什么都不退役，则是 1574331 个体素与
  1916340 个三角；随包发布的容器读作 1577827 个体素与 1916371 个三角）。那个
  25.9 GB 是一个规模估算，不是打印出来的计数器，所以本页引用逐出的字节数。两者都
  是 `--full` 用例；交付的默认层级保留 `TightBudgetPressureTest`，断言的是边界本
  身，而不是某次烘焙的字节数字（`stats` 回复报告环境设定的 4 MiB 上限，一次上传
  计进了计数，8 个头部节点之上的那一帧也确实绘制了）。剩下的那条边界属于 dev2：
  缓存退不掉当前帧正在绘制的那个条目，所以一个大于上限的表示会一直常驻到这一帧结
  束。本 worktree 打印出
  `one 8379304 byte entry sits above the 2097152 byte ceiling (live 8379304, entries 1)`
  ，旁边是 `1 entries / 8.0 MiB live`；留档的那次运行打印的是
  `1 entries / 4.2 MiB live`，对照的是同一个 2 MiB 上限。
