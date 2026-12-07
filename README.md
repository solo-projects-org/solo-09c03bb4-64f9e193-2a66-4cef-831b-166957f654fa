# 预制厂碳盘查 · 合格配方最小碳排差额分析（Flask + SQLite + Docker Compose）

碳盘查员上传整批核算数据（最多 **80 套**合格配方的每立方米用料、各材料**排放因子闭区间**、
参考配方用料与**核证总排放闭区间**），网页上反复勾选“入选配方”，系统对**每一套勾选配方**
求出：在所有约束下，它与入选配方最低排放之间**可能达到的最小差额**；并给出达到该差额的
**一组因子**与**当时全部入选配方的排放/逐项贡献**，供人工复算。差额为 0 的配方可以在某组
可行因子下达到最低排放（允许并列）。

年度整理核证档案时，还可以在网页上从生效批次勾选最多 **10 条**待整理的核证参考记录，
系统搜索**数量最少的一组留下**，使新批允许的整组材料因子取值与原批**完全相同**，
确认后用原材料、原配方与保留记录发布归档新批（详见第 2A 节）。

---

## 1. 数学模型

材料 `m` 的共用排放因子记为 `f_m`，满足闭区间 `lo_m ≤ f_m ≤ hi_m`。
配方 `k` 的每立方米用料向量为 `a_k`，总排放：

```
E_k(f) = Σ_m a_{k,m} · f_m
```

参考配方 `r`（用料 `b_r`，核证区间 `[L_r, U_r]`）要求：

```
L_r ≤ Σ_m b_{r,m} · f_m ≤ U_r      （所有参考配方同时满足）
```

因此可行因子集合 `F` 由材料区间与全部参考核证区间共同界定。对勾选集合 `S` 中的目标配方 `i`：

```
d_i* = min_{f ∈ F} ( E_i(f) − min_{j ∈ S} E_j(f) )
```

引入辅助变量 `δ`，等价为线性规划（SciPy `linprog` / HiGHS 求解）：

```
min δ
s.t. δ ≥ E_i(f) − E_j(f)        ∀ j ∈ S
     f_m ∈ [lo_m, hi_m]
     L_r ≤ b_r·f ≤ U_r           ∀ 参考配方 r
     δ ≥ 0
```

每套勾选配方**独立求解一次**，得到各自的最优因子向量 `f*`（不同配方的 `f*` 可以不同）；
页面与导出 JSON 同时给出该 `f*` 下所有入选配方的排放、逐项贡献与约束校验。

---

## 2. 用 Docker Compose 启动（推荐）

```bash
docker compose up --build
```

启动后打开：

- 网页：<http://localhost:5000>
- 健康检查：<http://localhost:5000/healthz>
- 样例 JSON：<http://localhost:5000/sample.json>
- 归档示例 JSON：<http://localhost:5000/archive-sample.json>

容器启动时会自动初始化 SQLite（挂载卷 `carbon-data → /app/data`，重建容器不丢批次），
并把随仓库附带的 `sample/sample.json`（7 种材料、8 套配方、2 条核证参考）作为
**内置样例批次 `SAMPLE-0001`** 入库并设为唯一生效批次。打开网页即自动全选并算出 8 套结果。

网页上还可以：

- **上传整批 JSON**：点击上传区/拖拽/选择文件，或展开“粘贴 JSON 文本上传”；
- **载入内置样例**：把样例作为一个新批次入库并生效（走完整上传校验链路）；
- **载入归档示例（6 条核证）/ 下载归档示例**：年度整理功能的一键演示数据；
- **下载样例 JSON** 作为模板；
- **批次历史**：查看所有核算批次与唯一“生效中”标记；
- 勾选/取消配方（防抖自动重算，也可点“重新计算差额”）、全选/清空；
- 每套结果展开“复算明细”：因子取值表、入选配方排放表、逐项贡献矩阵、参考区间校验；
- 复制单套复算 JSON，或导出全部结果 JSON；
- 在“年度整理”区勾选最多 10 条待整理核证记录、试算最小保留方案并确认发布归档新批。

> 换批语义：上传先在事务外完成解析与可行性（矛盾）判定，再在**一个 SQLite 事务**里
> 插入新批次并切换生效指针。数据矛盾（可行因子域为空）、格式错误或保存失败时，
> 接口返回 422/500 且**原生效批次保持不变**；WAL 模式保证换报写入期间查数请求照常服务。
> 任何分析请求都只读 `active_pointer` 指向的唯一生效批次，响应与页面均显示批次号。

---

## 2A. 年度整理：核证参考记录归档（最小保留子集）

### 业务规则

- 盘查员在网页“年度整理”区从**生效批次**的核证参考记录中勾选最多 **10 条**作为
  “待整理”候选；**未勾选的记录照留**新批。每条记录的核证**上下限作为一个整体一起留或撤**。
- 在候选记录中选出**数量最少的一组留下**，使新批核算允许的**整组材料因子取值与原批完全相同**
  （可行因子集合 `F` 不变），撤下的记录留在旧批。
- 网页列出**保留项**与**撤下项**，并给出每条撤下记录的可行域蕴含校验；试算只读不写库，
  **试算期间仍可换报**。
- 确认时若试算依据的原批已被换掉，接口返回 **409 `batch_changed`**，网页提示重新核对；
  发布走单个 SQLite 事务，**保存失败则沿用当时的生效批次**。
- 确认后用**原材料、原配方与保留的核证记录**发布新批（新批来源标记 `archive`），
  旧批整包保留在批次历史中。

### 数学模型与搜索

材料盒子 `B = {f : lo_m ≤ f_m ≤ hi_m}`，原批参考约束 `c_1..c_r`，原可行域
`F_0 = B ∩ {全部 c_r}`。对某个候选保留子集 `T`，新可行域
`F(T) = B ∩ {照留约束} ∩ {T 中约束}`。因新批约束只少不多，恒有 `F_0 ⊆ F(T)`，
故只需验证每条撤下约束在 `F(T)` 上仍被蕴含：

```
上限行  b·f ≤ U ： max_{f∈F(T)} b·f   ≤ U
下限行 -b·f ≤ -L： max_{f∈F(T)} -b·f  ≤ -L   ⇔  min_{f∈F(T)} b·f ≥ L
```

两行均成立则撤下记录被 `F(T)` 蕴含、两域相等。候选按保留个数从 0 到 |C| 枚举子集
（最多 10 条，`2^10 = 1024` 个子集，每个子集至多 20 个 LP，实测满规模约 1.2 秒），
同规模按下标字典序取第一个可行子集，结果确定可复现。全部 LP 复用 SciPy HiGHS。

### 归档示例

页面点击“**载入归档示例（6 条核证）**”（或下载 `sample/archive-sample.json`）入库一个
含 6 条参考记录的批次：`REF-A/REF-B` 为独立约束，`REF-C` 为宽松重复（可撤），
`REF-D/REF-E` 为同区间重复对（共同承重、留一即可），`REF-F` 为独立紧约束（不可撤）。
勾选 `REF-C/REF-D/REF-E/REF-F` 试算，最小保留方案撤下 `REF-C` 与 `REF-E`、
保留 `REF-D/REF-F`（连同照留的 `REF-A/REF-B` 共 4 条），新批 8 套配方的最小差额
与原批**逐套完全一致**。

### 归档相关 HTTP API

| 方法与路径 | 说明 |
|---|---|
| `GET /archive-sample.json` | 归档示例 JSON（6 条核证参考） |
| `POST /api/load-archive-sample` | 归档示例作为新批次入库并生效 |
| `POST /api/archive/plan` | 试算：`{"selected": [2,3,4,5]}`（下标或参考 id，1–10 条），只读不写库 |
| `POST /api/archive/commit` | 确认：`{"source_batch_id": "...", "selected": [...], "name": "可选"}`，发布归档新批 |

试算响应关键字段：`source_batch_no/source_batch_id`、`kept_records[]`（保留项）、
`removed_records[]`（撤下项）、`removed_checks[]`（每条撤下记录在保留域上的极值区间与
`holds` 蕴含结论）、`equivalent`、`subsets_checked`、`lp_solves`、`elapsed_ms`。
错误约定：`400 bad_archive_selection/bad_archive_request/bad_json`、
`409 batch_changed`（原批已被换掉，需重新核对）、`422 contradiction`、
`500 save_failed/archive_plan_failed/archive_commit_failed`（生效批次不变）。

---

## 3. 本地直接运行（无 Docker）

需要 Python 3.11+（开发验证使用 3.11；镜像使用 3.12）：

```bash
python3 -m pip install -r requirements.txt
python3 -m app.cli bootstrap          # 建表并播种样例（可选，Web 启动也会兜底）
# 方式 A：gunicorn（与容器相同的工厂命令）
CARBON_DATA_DIR=./data python3 -m gunicorn --bind 0.0.0.0:5000 \
    --workers 2 --threads 4 --timeout 180 'app.web:create_app()'
# 方式 B：Flask 开发服务器
CARBON_DATA_DIR=./data python3 -m flask --app app.web:create_app run --host 0.0.0.0 --port 5000
```

`CARBON_DATA_DIR` 可改 SQLite 目录，默认 `./data`（已在 `.gitignore`）。
其它命令：`python3 -m app.cli list` 查看批次。

---

## 4. 上传 JSON 格式

顶层对象：

| 字段 | 含义 |
|---|---|
| `materials` | 材料数组，≥1 种，每种含 `id`、`name` 与因子闭区间 |
| `recipes` | **1–80 套**合格配方，每套含 `id`、`name`、`usage`（每立方米用料，非负） |
| `references` | 参考配方数组（可为空），每条含 `usage` 与核证总排放闭区间 |
| `name`（可选） | 批次显示名称 |

推荐写法（与 `sample/sample.json` 一致）：

```json
{
  "name": "我的核算批次",
  "materials": [
    {"id": "cement", "name": "水泥", "unit": "kgCO2e/kg",
     "factor_min": 0.72, "factor_max": 0.95}
  ],
  "recipes": [
    {"id": "R1", "name": "C30", "usage": {"cement": 280}}
  ],
  "references": [
    {"id": "REF1", "name": "A 标段核证",
     "usage": {"cement": 300},
     "certified_min": 250, "certified_max": 310}
  ]
}
```

兼容写法（解析器对常见命名与结构做了别名兼容）：

- 区间：`"factor": [lo, hi]`、`"factor_range": {"min": lo, "max": hi}`、
  `factor_min/factor_max`、中英文键（`因子区间`、`下限/上限`、`核证区间` 等）；
- `usage`：① 与 `materials` 同序的数值数组 `[280, 60, ...]`；
  ② `{材料 id 或名称: 用量}` 对象；③ `[{"material": "cement", "quantity": 280}]` 明细；
- 顶层键也接受 `材料 / 合格配方 / 参考配方 / emission_factors / formulas` 等别名，
  或把整包放在 `data` / `batch` 信封里；
- 区间上下限必须满足 `下限 ≤ 上限`；配方超过 80 套、引用未声明材料、JSON 非法等均拒绝。

### HTTP API（均返回 JSON）

| 方法与路径 | 说明 |
|---|---|
| `GET /healthz` | 健康检查，回显当前生效批号 |
| `GET /api/active` | 当前唯一生效批次（摘要 + 归一化数据） |
| `GET /api/batches` | 批次历史（含 `is_active`） |
| `GET /api/batches/<id>` | 指定批次详情（历史只读） |
| `GET /sample.json` | 内置样例文件 |
| `GET /archive-sample.json` | 年度整理归档示例文件（6 条核证参考） |
| `POST /api/upload` | 上传整批：`application/json` 请求体，或 `multipart/form-data` 的 `file` 字段 |
| `POST /api/load-sample` | 把内置样例作为新批次入库并生效 |
| `POST /api/load-archive-sample` | 把归档示例作为新批次入库并生效 |
| `POST /api/analyze` | `{"selected": [0, 2, "R-C40-01"]}`（下标或配方 id，可混合、自动去重排序） |
| `POST /api/archive/plan` | 归档试算：`{"selected": [2, 3]}`（核证记录下标或 id，1–10 条），只读 |
| `POST /api/archive/commit` | 归档确认：携带 `source_batch_id`，发布归档新批（409 见第 2A 节） |

分析响应关键字段：`batch_no`（本次使用的生效批次号）、`results[]`，每套含
`gap`（可复算的最小差额）、`optimal_gap`（LP 目标值）、`tie`（差额为 0/可并列）、
`factors[]`（达到差额的因子）、`factor_checks[]`（区间校验）、
`emissions[]`（各入选配方排放）、`contributions[][]`（逐项用量×因子）、
`min_emission`、`min_positions`、`reference_checks[]`（核证区间校验）。

错误约定：`400 bad_json/bad_selection/empty_upload/bad_archive_selection/bad_archive_request`、
`409 batch_changed`（归档确认时原批已被换掉）、
`422 invalid_data/contradiction`（数据问题，原批次保留）、
`500 save_failed/analysis_failed/archive_plan_failed/archive_commit_failed`（保存失败已回滚，原批次保留）、
`413` 超过 32 MiB。

---

## 5. 目录结构

```
.
├── app/
│   ├── schema.py      # 宽容解析/归一化/校验（≤80 套等业务规则）
│   ├── optimizer.py   # 可行域检查 + 最小差额 LP（SciPy/HiGHS）
│   ├── archive.py     # 年度整理：最小保留子集搜索 + 可行域等价 LP 蕴含校验
│   ├── db.py          # SQLite  schema、批次事务、生效指针、审计记录
│   ├── services.py    # 上传换批/播种/分析/归档编排与错误码
│   ├── web.py         # Flask 工厂与路由
│   └── cli.py         # `python -m app.cli bootstrap|list`
├── templates/index.html
├── static/styles.css, static/app.js   # 原生 JS 单页，无 CDN 依赖
├── sample/sample.json                 # 随网页附带的样例
├── sample/archive-sample.json         # 年度整理归档示例（6 条核证参考，含冗余/重复对）
├── scripts/selftest.py                # 179 项自动化自测
├── Dockerfile, docker-compose.yml, docker-entrypoint.sh, requirements.txt
└── README.md
```

---

## 6. 自测与验证

### 已自动化并通过（`python3 scripts/selftest.py`，179 项断言全过）

- 样例解析、7 材料/8 配方/2 参考结构与约束；
- 中英文别名、三种 `usage` 写法、区间多种结构、反向区间/缺料/超 80 套/坏 JSON 拒绝；
- 手工可解案例精确值：`f1∈[1,3], f2∈[2,4], f1+f2=4` 时，
  目标 A/B 最小差额为 **0**、目标 C 最小差额为 **2.0**，最优因子 `(2,2)`，
  排放 `(A,B,C)=(2,2,4)`，A/B 并列最低；
- 矛盾数据（核证区间与因子区间不相容）被识别为 `contradiction`；
- Flask test client + 临时 SQLite 全链路：页面/静态/样例/分析/校验、
  矛盾与坏数据上传后生效批次不变、multipart 上传换批、历史中恰好一个生效标记、
  模拟 SQLite 保存失败返回 500 且原批次保留、上传审计记录；
- 3 线程并发查数 + 1 线程连续换批 6 次，无异常且最终恰好一个生效批次；
- **年度整理（新增 65 项断言）**：
  - 最小保留子集数学：冗余记录可撤、非冗余/强约束必留、上下限整体留撤、
    撤下记录在保留域上的极值仍落在核证闭区间内；
  - 可行域等价：新旧批次在 3 材料全部 `{-1,0,1}` 方向（共 26 个 LP）上极值点完全相同，
    且 8 套（手工案例 3 套）配方最小差额逐套一致；
  - 候选归一化：id/下标混合、去重排序、空候选/越界/超 10 条拒绝；
  - 归档示例 `archive-sample.json` 结构与主场景结论（撤 REF-C/REF-E、留 REF-D/REF-F）；
  - HTTP 全链路：试算只读不写库、缺源批次 400、试算后换报再确认返回 **409 `batch_changed`**
    且生效批次不变、确认发布 201 且新批材料/配方不变参考为保留 4 条、
    模拟归档保存失败 500 并沿用当时生效批次、`upload_attempts` 含 archive 成功/失败审计；
- `node --check static/app.js` 语法通过。

### 额外的真实运行验证（在本开发沙箱中实际执行）

- 用与容器相同的命令 `gunicorn ... 'app.web:create_app()'` 起真实 HTTP 服务，
  `curl` 验证：`/healthz`、页面、静态资源、`/sample.json`、`/archive-sample.json`；
  样例全选 8 套分析数值与独立探查一致（如 `SAMPLE-0001` 全选时
  `R-C25-02` 差额 0、`R-C30-02` 最小差额 ≈ 10.916 为非零最佳）；
  矛盾上传 422 且批次仍为 `SAMPLE-0001`；手工案例 HTTP 端到端得到
  A=0/B=0/C=2；multipart 上传与批次历史正确；
- **归档 HTTP 端到端实测**：载入归档示例（6 参考）→ 试算候选 `[2,3,4,5]`
  返回保留 `REF-A/B/D/F`、撤下 `REF-C/REF-E`，枚举 10 个子集、40 次 LP、约 33 ms；
  试算后他处上传换报，再用旧 `source_batch_id` 确认得到 **409 `batch_changed`**
  且生效批次保持为换报后的批次；重新试算确认后发布 `archive` 新批（4 参考），
  新旧两批 8 套配方最小差额向量**完全一致**，批次历史中原批保留、新批唯一生效；
- 用 jsdom 加载真实 `index.html + app.js` 对接真实 gunicorn 服务做了 **47 项交互冒烟**
  （归档主流程 30 项 + 换报冲突 7 项 + 候选上限 10 项）：归档表记录渲染、
  候选勾选/清空/计数、**12 条记录时候选满 10 条后其余勾选框禁用与全选警告**、
  未勾选试算警告、试算保留/撤下清单与蕴含校验、确认弹窗打开/取消/确认、
  自定义新批名、发布后归档表按新批参考数重渲染并自动重算差额、
  409 时警告“重新核对”并同步到新生效批次、全过程无页面错误；
- 满规模性能：80 套配方 × 12 材料 × 4 参考、全选求解 80 个 LP，
  总耗时约 **0.18 秒**，无区间/核证约束违例，排放复算自洽；
  归档 10 候选最坏情形实测 **673 个子集 / 1418 次 LP ≈ 1.2 秒**，
  10 条全冗余情形仅 1 个子集 20 次 LP ≈ 0.01 秒；
- `docker-compose.yml` 通过 YAML 解析与字段核对。

### 已实现（对照需求）

- Flask 网页 + SQLite 核算批次持久化；Docker Compose 一键启动；网页附样例
  （仓库文件 + 首启自动播种 + 页面按钮/下载）；
- JSON 整批上传与宽容解析、≤80 套强校验；因子闭区间 + 参考核证闭区间
  共同界定可行域，上传即做矛盾判定；
- 勾选集合反复变化自动/手动重算；逐套最小差额 LP；零差额并列标记；
  每套给出最优因子、区间/核证校验、当时全部入选配方排放与逐项贡献，
  支持复制单套 JSON 与导出全部结果；
- 唯一生效批次指针 + 批号展示；事务化换批；矛盾/保存失败沿用原批次；
  WAL 并发读；审计表记录上传尝试；
- **年度整理归档**：网页从生效批次勾选最多 10 条待整理核证记录（未勾选照留、
  上下限整体留撤）；LP 子集搜索给出数量最少的保留组并严格证明可行因子域与原批相同；
  页面分列保留项/撤下项与逐条蕴含校验；试算只读、期间允许换报；确认携带源批次 id，
  原批被换掉时 409 提示重新核对；用原材料、原配方与保留记录事务化发布新批，
  保存失败沿用当时生效批次；附 6 参考归档示例与页面载入/下载入口。

### 未完成 / 环境限制（如实说明）

- 本沙箱**没有 Docker 守护进程且无 root**，因此未在此处实际执行
  `docker compose build/up`；已用相同的 gunicorn 工厂命令、相同依赖版本
  （Flask 3.0.3 / scipy 1.14.1 / gunicorn 23.0.0）在 Python 3.11 下完成等价运行验证，
  Dockerfile 基于 `python:3.12-slim`（上述依赖均有对应 wheel；新增样例随
  `COPY sample ./sample` 进入镜像，无需改 Dockerfile），Compose YAML 已校验；
- 没有可用的无头浏览器，未做真实浏览器截图/视觉走查；前端交互由 jsdom 级
  DOM 冒烟覆盖（布局/CSS 渲染未在真实浏览器中目视）；
- 按任务范围未实现登录鉴权、多用户与批次手动回切 UI（历史只读；
  失败自动保留原批次已满足“沿用原批次”语义）；归档操作同样无权限控制，
  与现有上传接口一致，部署时应在网关层加访问控制；
- 求解使用 SciPy/HiGHS 双精度线性规划；若上传数值量级极端（如 1e12 以上），
  建议先做单位归一化，当前容差面向常规 kg/m³、kgCO₂e/kg 量级。归档蕴含校验
  采用 `1e-7 + 1e-9×量级` 容差，常规量级下误判风险可忽略；
- 归档候选上限固定为 10 条（按需求），超过请分多次整理；单次试算最坏
  `2^10` 子集、约 1.2 秒，满足网页交互预期。
