# governed-ontology

[English](https://github.com/workdd/governed-ontology/blob/main/README.md) | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | **简体中文**

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)

**从关系型数据库在 [Apache AGE](https://age.apache.org/) 上构建本体图谱，并对其进行治理：** 每个节点谁可以看到，图谱在任意日期是什么样子，每次变更由谁批准。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="同一条 Cypher 查询对 sales_north 返回不同的行，对 support 被拒绝，加上 as_of 则返回一月份的名称" width="100%"></p>

**[在线演示](https://workdd.github.io/governed-ontology/)**：在仪表盘中查看访问权限和时间场景，由 CI 在真实的 PostgreSQL 上生成。

**状态：alpha (0.1)。** 已在 PostgreSQL 16 与 AGE 1.6.0 上测试。读者角色无论用哪种 Cypher 形式都无法读取隐藏的行、边或路径，也无法通过报错推断隐藏的值。但 PostgreSQL 向所有角色公开的目录元数据仍然可见：大致行数、标签名、策略内容和角色名。超级用户、表的所有者以及 `vle_roles` 中的角色被信任可查看整个图谱。`init` 的 LLM 选项仍处于实验阶段。详见[威胁模型](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)；如发现绕过方法，请参阅 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)。

**范围。** 把关系型数据投影为受治理的图谱：表和键成为标签和边，访问权限、历史和变更审批随之而来。超出这一映射的业务概念、词汇表和语义约束不在建模范围内；如有需要，请搭配语义层使用。

## 与 NVIDIA Auto Ontology 的对比

两个工具都能发现模式中未声明的关系，因此我们在这一点上进行了测量：70 个公开的 [BIRD](https://bird-bench.github.io/) 数据库（dev 10 个，train 60 个），删除其外键并作为标准答案（637 个列对），所有 LLM 调用都使用同一个 Claude 模型。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg" alt="70 个 BIRD 数据库中的 637 个声明键：governed-ontology 找到 418 个，Auto Ontology 找到 303 个；LLM 调用 70 次对 2,770 次" width="100%"></p>

- 在 637 个声明的键中，governed-ontology 找到 418 个（66%），Auto Ontology 找到 303 个（48%）。两者都找到 249 个，只有 governed-ontology 找到 169 个，只有 Auto Ontology 找到 54 个，两者都漏掉 165 个。
- 精确率：93% 对 89%（错误的边 31 条和 37 条）。部分错误的边是实际存在但 BIRD 未声明的引用，例如 `tags.wikipostid -> posts.id`。
- LLM 调用：70 次对 2,770 次；耗时 12 分钟对 152 分钟。Auto Ontology 的调用还会生成 governed-ontology 不生成的术语、指标和描述。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg" alt="每个数据库的召回率：governed-ontology 更高 31 个，相同 30 个，Auto Ontology 更高 9 个" width="100%"></p>

- 按数据库看，governed-ontology 找到更多键的有 31 个，Auto Ontology 有 9 个，相同的有 30 个。
- governed-ontology 落后的键，大多指向非主键或唯一键的列（governed-ontology 只连接到这两种键）、是复合键，或者列名带有本表名，例如 `c_nationkey -> n_nationkey`。案例和每个数据库的结果：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

把同一比较画成 codebase_community 的图（所有数据库：[bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)）：

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg" alt="codebase_community 表图，每个键按哪个工具找到着色" width="100%"></p>

- 指向 `users` 的键两个工具都找到了。指向 `posts` 的键中，Auto Ontology 漏掉了包括自引用 `posts.parentid` 在内的 4 个；governed-ontology 找到全部 13 个。
- 其他方法（基于 10 个 dev 数据库）：每张表调用一次的 `--llm-propose`（68 次）多找到一个键；加上 LLM 判定（`--llm`）多调用 367 次，找到的键相同（[bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)）。
- dev 的 Auto Ontology 结果是之前的运行；train 使用同一个 Auto Ontology 提交运行。

方法、注意事项和复现命令：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

| | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) | governed-ontology |
| --- | --- | --- |
| 用途 | 为 text-to-SQL 智能体提供上下文：术语、映射、指标、血缘 | 由 PostgreSQL 强制执行访问权限和历史的图谱 |
| 关系 | 模型提出外键候选，经数据确认后保留 | 由 LLM 读取一次的模式命名约定，或由 LLM 判定或提出；每个候选都必须通过值包含检查 |
| 访问权限 | MCP 调用以应用中已登录用户的权限运行 | 每个标签上的 GRANT、行级安全和行 ACL，由 `audit` 按角色检查 |
| 时间 | README 中未说明 | 每一行都有有效时间版本；`as_of` 可读取任意过去时刻 |
| 变更审核 | 专家在 UI 或 API 中认证术语 | 规格版本由不同的数据库角色提出和批准，由触发器强制执行 |
| 运行形态 | Web 应用、后端、采集和 MCP 服务 | 连接到你的数据库的一个 Python 包 |

当智能体需要通过 SQL 回答业务问题时，请使用 Auto Ontology。当图谱必须只向每个用户展示其有权查看的内容，并且按其询问的时间点展示时，请使用 governed-ontology。

## 功能

| | |
| --- | --- |
| **从源数据生成本体** | 表成为顶点标签，外键成为边标签，源数据库的 `SELECT` 授权成为每个标签的读者。 |
| **无人声明的关系** | 没有外键却引用另一张表的列，按模式自身的命名约定（由 Claude 读取一次或由你编写）找出并用数据确认；名称看不出含义的列可以交给 Claude 判定。每条推断出的边都带着证据进入审核。 |
| **在每条 Cypher 路径上都成立的访问控制** | 生成的行级安全覆盖带标签和不带标签的匹配、边及其两端顶点，并拒绝执行会忽略 RLS 的 AGE 函数。源数据中的某一列可以决定每一行由哪个角色可见。 |
| **任意时间点** | 每次加载都把发生变化的顶点和边保存为新版本。只需一个设置 `governed_ontology.as_of`，所有查询都变成对过去的查询。 |
| **经过批准的本体变更** | 新的本体版本需要提出、由他人批准并认证后才能应用。这由 PostgreSQL 强制执行，而不是客户端。 |
| **泄露审计** | `audit` 以每个角色的身份查询图谱，与已批准规格允许的范围比较，并报告规格中未列出的授权。 |

## 快速开始

```bash
pip install 'governed-ontology[llm]'          # 需要 MCP 服务器时再加 "[mcp]"
ant auth login                                  # 或设置 ANTHROPIC_API_KEY：--llm-naming 会调用 Claude
export ONTOLOGY_SOURCE_DSN=postgresql://...   # 关系型源数据库，只读
export ONTOLOGY_DSN=postgresql://...          # 安装了 AGE 的 PostgreSQL，图谱所在处
governed-ontology init --schema shop --graph shopgraph --llm-naming -o ontology.yaml   # 根据模式和授权生成草稿
# 编辑 ontology.yaml：提出之前设置 governance.approvers（以及行 ACL）
governed-ontology ontology install                                                 # 治理表，只需一次
governed-ontology ontology propose ontology.yaml                                   # 提交审核 ...
ONTOLOGY_DSN=postgresql://reviewer@... \
governed-ontology ontology approve --graph shopgraph --version 1                   # ... 由审批角色批准
governed-ontology apply --graph shopgraph                                          # 标签与访问策略
governed-ontology load  --graph shopgraph --as-of 2026-01-01                       # 带版本的行
governed-ontology audit --graph shopgraph                                          # 按角色检查泄露
```

使用合成商店数据库的五分钟演练见[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes)。

## 在仪表盘中查看

**在线演示：[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/)**。这是 CI 在全新的 PostgreSQL 和 AGE 上运行 `examples/shop/demo.sh` 后重新生成的静态副本。页面上的每个答案都来自数据库；角色和时间按场景固定。想改动就自己运行脚本。

演示每月加载一次合成商店，共四次：

| 加载 | 源数据的变化 |
| --- | --- |
| 2026-01-01 | 首次加载 |
| 2026-02-01 | 客户 Cyd 从 north 移到 south；Ada 下了订单 103 |
| 2026-03-01 | Brook 的订单 101 被取消：订单和付款从源数据中删除 |
| 2026-04-01 | Ada 改名为 "Ada L." |

每个场景把同一条查询并排运行；每一栏画出该角色在该时间能看到的图，淡色节点是它看不到的部分。点击图片打开在线演示中的对应场景。

**访问权限。** sales_north 和 sales_south 只看到本地区的客户；Orders 没有行 ACL，所以两者都能看到所有订单，但只看到指向自己可见客户的边。finance 有 Orders 和 Customers 的授权，但行 ACL 隐藏了所有客户以及指向他们的边。support 没有 Orders 的授权，被拒绝。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=0#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="四栏：sales_north 看到 Ada L.，sales_south 看到 Cyd，finance 只看到订单，support 被拒绝访问 Orders" width="100%"></a></p>

**有效时间（`as_of`）：客户换了地区。** 一月时 Cyd 在 sales_north 的视图中；从二月起在 sales_south 的视图中。行 ACL 也按那个时间的版本检查。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=1#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-valid-time.png" alt="四栏：sales_north 和 sales_south 的一月与二月，Cyd 从 north 栏移到 south 栏" width="100%"></a></p>

**有效时间：一个角色的四个月。** 每月月中 sales_south 看到的订单：一月是 Brook 的订单 101，二月加入 Cyd 的订单 102，从三月起订单 101 消失。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=2#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-timeline.png" alt="sales_south 从一月到四月的四栏：订单 101，然后 102，之后只有 102" width="100%"></a></p>

**有效时间：删除的行仍留在过去。** 从源数据删除订单 101 及其付款后，加载会关闭它们的版本而不是抹掉：按二月查询 finance 仍能看到两者，按三月查询它们已消失。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=3#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-deleted.png" alt="finance 的两栏：二月付款 1000、1001 指向订单 100、101；三月只剩 1000 和 100" width="100%"></a></p>

**有效时间：属性变化。** 四月的加载为同一客户写入新版本：按三月查询返回旧名字，按四月查询返回新名字。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=4#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-renamed.png" alt="sales_north 的两栏：订单相同，三月是 Ada，四月是 Ada L." width="100%"></a></p>

**事务时间（`known_at`）。** 同一个问题，sales_north 现在的订单，分别按二月加载之前、四月加载之前和现在的图谱提问。每一栏都重现了当时运行的报告所显示的结果。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=5#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-known-at.png" alt="三栏：二月之前看到 Ada 和 Cyd 的订单 102；四月之前看到 Ada 的订单 100 和 103；现在同样的订单显示为 Ada L." width="100%"></a></p>

仪表盘、场景文件、本体结构图和静态导出：[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#dashboard)。

## 访问权限与版本一览

**角色能看到哪些行。** 读者的每次 Cypher 读取都在 PostgreSQL 中经过相同的检查，无论查询形式如何。

```mermaid
flowchart TD
  q["角色执行 Cypher：MATCH (n)、MATCH (n:Label)、()-[e]->() 或路径"] --> g{"GRANT：该角色或其所属角色是否为此标签的读者？"}
  g -- "否" --> deny1["拒绝：带标签的匹配报权限错误，不带标签的匹配跳过该行"]
  g -- "是" --> acl{"行 ACL：角色是否为该行角色 region_{value} 的成员？"}
  acl -- "否，或值为 NULL 且 if_missing 为 deny" --> hide1["隐藏该行"]
  acl -- "是，或值为 NULL 且 if_missing 为 readers，或标签没有行 ACL" --> vt{"有效时间：_valid_from ≤ as_of，且 _valid_to 不存在（仍有效）或 as_of < _valid_to？"}
  vt -- "否" --> hide2["隐藏该行：该时刻它不存在"]
  vt -- "是" --> edge{"该行是边吗？"}
  edge -- "否" --> ok["返回该行"]
  edge -- "是" --> ends{"两端顶点按同样规则是否可见？"}
  ends -- "否" --> hide3["隐藏该边，不泄露被隐藏顶点的 id"]
  ends -- "是" --> ok
  q -. "可变长度路径或图统计" .-> vle{"角色是否在某个图谱的 vle_roles 中？"}
  vle -- "否" --> deny2["拒绝：已撤销 EXECUTE"]
  vle -- "是" --> trusted["执行：被信任可查看整个图谱"]
  classDef pass fill:#e6f4ea,stroke:#34a853,color:#111
  classDef block fill:#fce8e6,stroke:#d93025,color:#111
  class ok,trusted pass
  class deny1,deny2,hide1,hide2,hide3 block
```

**本体版本如何流转。** 每一步都由触发器强制执行，客户端无法跳过。

```mermaid
stateDiagram-v2
  [*] --> review: ontology propose（版本必须更新）
  review --> review: 由现行策略指定的角色批准，提出者不可
  review --> certified: 有效票数 ≥ min_approvals（新旧策略中更严格者）
  review --> rejected_stale: 更新的版本先被认证
  certified --> superseded: 更新的版本被认证
  certified --> applied: apply，与 apply_log 同一事务，按图谱加锁
  applied --> superseded: 更新的版本被认证
  superseded --> [*]
  rejected_stale --> [*]
  state "无法再被批准" as rejected_stale
  state "已认证并已应用" as applied
```

权限从何而来、如何收回访问权限，以及 `as_of` 时间线：[docs/security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md)。

## 文档

| | |
| --- | --- |
| [指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | 演练、本体规格、关系推断（`--llm-naming`、`--llm`、`--llm-propose`）、命令、仪表盘、MCP |
| [访问控制与版本管理](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | 普通 RLS 遗漏的每条 Cypher 路径、如何收回访问权限、治理规则、架构、限制 |
| [基准测试](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | BIRD 对比如何运行和评分 |
| [设计笔记](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | 韩文 |

指南、安全文档和基准测试文档为英文。

## 开发

```bash
uv sync
uv run pytest        # 集成测试会在 Docker 中启动 apache/age:release_PG16_1.6.0
```

## 许可证

Apache-2.0
