# governed-ontology

[English](https://github.com/workdd/governed-ontology/blob/main/README.md) | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | **简体中文**

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**通过 MCP 把 AI 代理连接到 PostgreSQL，代理只能看到其数据库角色可读的内容。** 一条命令 `governed-ontology quickstart` 就把模式变成带有描述和业务术语、已审批并已加载的图，并输出 `claude mcp add` 命令。

**从关系型数据库在 [Apache AGE](https://age.apache.org/) 或不带扩展的普通 PostgreSQL 上构建本体图谱，并对其进行治理：** 每个节点谁可以看到，图谱在任意日期是什么样子，每次变更由谁批准。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="同一条 Cypher 查询对 sales_north 返回不同的行，对 support 被拒绝，加上 as_of 则返回一月份的名称" width="100%"></p>

**[在线演示](https://workdd.github.io/governed-ontology/)**：在仪表盘中查看访问权限和时间场景，由 CI 在真实的 PostgreSQL 上生成。

**状态：alpha。** 每个版本都在 CI 中于 PostgreSQL 16 与 AGE 1.6.0 上测试，plain 存储另在不含 AGE 的 PostgreSQL 17 上测试。读者角色无论用哪种 Cypher 形式都无法读取隐藏的行、边或路径，也无法通过报错推断隐藏的值。但 PostgreSQL 向所有角色公开的目录元数据仍然可见：大致行数、标签名、策略内容和角色名。超级用户、表的所有者以及 `vle_roles` 中的角色被信任可查看整个图谱。`init` 的 LLM 选项仍处于实验阶段。详见[威胁模型](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)；如发现绕过方法，请参阅 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)。

**范围。** 把关系型数据投影为受治理的图谱：表和键成为标签和边，访问权限、历史和变更审批随之而来。在这一映射之上，它还保存标签的含义以及基于标签定义的业务术语：由 LLM 起草，与规格的其他部分一起审批；每个角色只能拿到自己可读标签的含义。类层次、公理等本体约束不在建模范围内。

**图存储。** 图谱可以放在 Apache AGE 中（用 Cypher 查询），也可以放在普通 PostgreSQL 表中（用只读 SQL 以及邻居、路径查询）。普通 PostgreSQL 存储不需要任何扩展，因此也能用于无法安装 AGE 的托管 PostgreSQL 服务。两者使用相同的 spec、审批、行级安全、历史和 audit；没有 AGE 的数据库无需任何配置即使用普通存储（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql)）。图谱也可以放在 Neo4j Enterprise 中：访问由 Neo4j 自身的权限强制执行，审批、加载记录和角色成员关系仍留在 PostgreSQL（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise)）。图谱也可以同样放在 Memgraph Enterprise 中，访问控制只到标签级别（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise)）。

| 存储 | 查询 | 访问由谁强制 | `as_of`、`known_at` |
| --- | --- | --- | --- |
| Apache AGE | Cypher | PostgreSQL 行级安全 | 支持 |
| 普通 PostgreSQL | 只读 SQL、邻居、路径 | PostgreSQL 行级安全 | 支持 |
| Neo4j Enterprise 5.26 | Cypher | Neo4j 标签与属性权限 | 支持：每个时间点读取该时刻的图谱副本，首次查询时创建 |
| Neo4j Community | 不支持 | 无：Community 没有角色，无法隔离读者，`apply` 会拒绝 | |
| Memgraph Enterprise 3.15 | Cypher，不含 `CALL` | Memgraph 标签与边类型权限，无行 ACL。本项目未实测（许可证）；`apply` 在使用前于你的实例上探测每个读者 | 不支持：仅当前图谱 |
| Memgraph Community | 不支持 | 无：没有许可证密钥就没有权限和模拟用户，`apply` 会拒绝 | |
| SQL Server 2022 图表 | 不支持 | 有行级安全，但读者可以通过自己 `WHERE` 子句中的错误读出被隐藏行的值（[调查结果](https://github.com/workdd/governed-ontology/blob/main/docs/sqlserver.md)） | |

Neo4j 和 Memgraph 支持以 Enterprise 为准：两者的 Community 版不提供读者之间的角色隔离。

**源数据库。** `init`、`grants`、`load` 和 `simulate` 读取的关系型源可以是 PostgreSQL，也可以是 MariaDB/MySQL；图谱仍放在上面的某个存储中。

| 源 | `--source` | 读者来自 | CI 测试 |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | 表 ACL（`SELECT` 授权） | PostgreSQL 16 和 17 |
| MariaDB、MySQL | `mysql://user:password@host:3306/database`，需要 `pip install 'governed-ontology[mariadb]'` | `mysql.tables_priv`、`mysql.db`、`mysql.columns_priv`：需授予登录账号对这些表的 `SELECT`，否则读者被报告为未确认，`load` 也不会据此撤销权限 | MariaDB 11.4；MySQL 使用相同的驱动和目录，CI 中未运行 |

在 MariaDB 中，数据库相当于 schema（`--schema` 默认为 DSN 中的数据库），授权对象的主机部分会被去掉（`'alice'@'%'` 即角色 `alice`，图数据库中须有同名角色），关系候选按图键的方式做区分大小写的精确比较（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources)）。

## 为什么需要

只在 AGE 的标签表上开启行级安全是不够的。在 PostgreSQL 16 和 AGE 1.6.0 上实测，无权查看某行的角色仍可以通过以下路径访问到它：

- **不带标签的 `MATCH (n)`。** 它读取父表 `_ag_label_vertex`，标签表上的策略在这里不生效。
- **`MATCH ()-[e]->()`。** 它读取父边表，一端被隐藏的边仍会返回该顶点的 id。
- **变长路径和图统计**（`[*2]`、`vertex_stats`、`age_graph_stats`）。它们读取 AGE 的全局图缓存，该缓存忽略行级安全，因此路径会穿过隐藏的顶点。AGE master 已在 [apache/age#2561](https://github.com/apache/age/pull/2561) 中修复，但尚未包含在任何发布版本中（1.8.0 及更早版本均未包含）。

governed-ontology 生成策略封住前两条路径，收回第三条路径背后函数的执行权限，并由 `audit` 以已批准规格中的每个读者角色查询图谱，与规格允许的范围比对（其他角色用 `--role` 添加）。测量结果：[为什么要生成访问策略](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)。

## 功能

| | |
| --- | --- |
| **从源数据生成本体** | 表成为顶点标签，外键成为边标签，源数据库的 `SELECT` 授权成为每个标签的读者。 |
| **无人声明的关系** | 没有外键却引用另一张表的列，按模式自身的命名约定（由 Claude 读取一次或由你编写）找出并用数据确认；名称看不出含义的列可以交给 Claude 判定。每条推断出的边都带着证据进入审核。 |
| **继承文档权限的分块** | `row_acl: {from: EDGE}` 让检索分块通过边继承其来源文档的访问权限，并保留历史：文档被共享后，其分块从那一刻起随之可见。[示例](https://github.com/workdd/governed-ontology/tree/main/demos/notes) |
| **在每条 Cypher 路径上都成立的访问控制** | 生成的行级安全覆盖带标签和不带标签的匹配、边及其两端顶点，并拒绝执行会忽略 RLS 的 AGE 函数。源数据中的某一列可以决定每一行由哪个角色可见。 建立索引后，在 2,000 个客户和 10,000 个订单上，读者查询单个客户只需 5 ms（[限制](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#limits)）。 |
| **任意时间点** | 每次加载都把发生变化的顶点和边保存为新版本；若标签指定了源表的变更时间列（如 `updated_at`），版本从该时间开始。只需一个设置 `governed_ontology.as_of`，所有查询都变成对过去的查询。 |
| **经过批准的本体变更** | 新的本体版本需要提出、由他人批准并认证后才能应用。这由 PostgreSQL 强制执行，而不是客户端。 |
| **随权限而定的含义** | `init` 起草描述、同义词以及“月收入”之类的业务术语，优先使用列注释，其余默认由 Claude 起草（`--no-llm-describe` 可关闭）。它们随规格一起审批；数据库只把可读标签的描述、以及所涉标签全部可读的术语交给每个角色。 |
| **泄露审计** | `audit` 以每个角色的身份查询图谱，与已批准规格允许的范围比较，并报告规格中未列出的授权。 |

## 在 LLM 智能体中使用

`governed-ontology mcp` 为 Claude Code、Claude Desktop、Cursor 或任何 MCP 客户端提供图谱。它以一个数据库用户登录且从不切换角色，因此限制在 PostgreSQL 中，而不在提示词里：即使智能体被诱导去查询隐藏的行，也会和该用户一样得到权限错误或空结果。查询是只读 Cypher，`as_of` 让智能体可以回答过去的问题。配置方法：[在智能体中使用](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp)。

## 快速开始

在自己的数据库上，一条命令就能把模式变成代理可以查询的图：

```bash
pip install governed-ontology
ant auth login                                  # 或设置 ANTHROPIC_API_KEY：init 会调用 Claude
governed-ontology quickstart --dsn postgresql://... --schema shop --graph shopgraph
```

它根据模式和授权起草规格，以单独的审批角色批准版本 1，应用访问策略，加载数据，并输出一条以某个读者角色连接的 `claude mcp add` 命令。在其他人依赖这张图之前，请把 `governance.approvers` 改为真正的审核人。

供他人使用的图，请逐步执行：

```bash
pip install governed-ontology
ant auth login                                  # 或设置 ANTHROPIC_API_KEY：init 会调用 Claude
export ONTOLOGY_SOURCE_DSN=postgresql://...   # 关系型源数据库，只读（MariaDB 用 mysql://...）
export ONTOLOGY_DSN=postgresql://...          # 图谱所在的 PostgreSQL（有无 AGE 均可）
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

## 演示

**[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/)** 在加载了四次的合成商店上，把同一条 Cypher 查询按不同角色、`as_of` 和 `known_at` 并排运行。每次推送到 main 时，CI 都会在全新的 PostgreSQL 和 AGE 上运行 `demos/shop/demo.sh` 重新生成。

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=0#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="sales_north、sales_south、finance、support 四栏各自看到同一商店图谱的不同部分" width="100%"></a></p>

更多演示，均使用合成数据、一条 Docker 命令即可运行：普通 PostgreSQL、Neo4j Enterprise 和 Memgraph 上的商店，以及继承文档权限的分块。**[全部演示及运行方法](https://github.com/workdd/governed-ontology/tree/main/demos)**

## 与 NVIDIA Auto Ontology 的对比

完整对比（英文）：**[docs/comparison-auto-ontology.md](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md)**。

两个工具都能发现模式中未声明的关系，因此我们在这一点上进行了测量：70 个公开的 [BIRD](https://bird-bench.github.io/) 数据库（dev 10 个，train 60 个），删除其外键并作为标准答案（637 个列对），所有 LLM 调用都使用同一个 Claude 模型。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg" alt="70 个 BIRD 数据库中的 637 个声明键：governed-ontology 找到 418 个，Auto Ontology 找到 303 个；LLM 调用 70 次对 2,770 次" width="100%"></p>

- 在 637 个声明的键中，governed-ontology 找到 418 个（66%），Auto Ontology 找到 303 个（48%）。两者都找到 249 个，只有 governed-ontology 找到 169 个，只有 Auto Ontology 找到 54 个，两者都漏掉 165 个。
- 精确率：93% 对 89%（错误的边 31 条和 37 条）。部分错误的边是实际存在但 BIRD 未声明的引用，例如 `tags.wikipostid -> posts.id`。
- LLM 调用：70 次对 2,770 次；耗时 12 分钟对 152 分钟。Auto Ontology 的调用还会生成术语、指标和描述；governed-ontology 用 `--llm-describe` 生成这些，自 0.6.0 起默认开启；本次对比未使用它。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg" alt="每个数据库的召回率：governed-ontology 更高 31 个，相同 30 个，Auto Ontology 更高 9 个" width="100%"></p>

- 按数据库看，governed-ontology 找到更多键的有 31 个，Auto Ontology 有 9 个，相同的有 30 个。
- governed-ontology 落后的键，大多指向非主键或唯一键的列（governed-ontology 只连接到这两种键）、是复合键，或者列名带有本表名，例如 `c_nationkey -> n_nationkey`。案例和每个数据库的结果：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

把同一比较画成 codebase_community 的图（所有数据库：[bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)）：

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg" alt="codebase_community 表图，每个键按哪个工具找到着色" width="100%"></p>

- 指向 `users` 的键两个工具都找到了。指向 `posts` 的键中，Auto Ontology 漏掉了包括自引用 `posts.parentid` 在内的 4 个；governed-ontology 找到全部 13 个。
- 其他方法（基于 10 个 dev 数据库）：每张表调用一次的 `--llm-propose`（68 次）多找到一个键；加上 LLM 判定（`--llm`）多调用 367 次，找到的键相同（[bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)）。
- 在 [#38](https://github.com/workdd/governed-ontology/issues/38) 之后测量，代码中没有命名规则。dev 的 Auto Ontology 结果是之前的运行；train 使用同一个 Auto Ontology 提交运行。请把 recall 视为偏乐观的数值：BIRD 的列名比大多数遗留模式更规整。命名约定步骤是在 10 个 dev 数据库上的早期测量之后设计的；60 个 train 数据库在这次测量之前没有使用过。

方法、注意事项和复现命令：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

| | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) | governed-ontology |
| --- | --- | --- |
| 用途 | 为 text-to-SQL 智能体提供上下文：术语、映射、指标、血缘 | 由 PostgreSQL 强制执行访问权限和历史的图谱 |
| 关系 | 模型提出外键候选，经数据确认后保留 | 由 LLM 读取一次的模式命名约定，或由 LLM 判定或提出；每个候选都必须通过值包含检查 |
| 访问权限 | MCP 调用以应用中已登录用户的权限运行 | 每个标签上的 GRANT、行级安全和行 ACL，由 `audit` 按角色检查 |
| 时间 | README 中未说明 | 每一行都有有效时间版本；`as_of` 可读取任意过去时刻 |
| 术语与描述 | 模型根据模式、元数据和查询历史起草，专家认证 | 由 `init` 根据列注释和 LLM 起草，随规格审批，由数据库按角色过滤 |
| 变更审核 | 专家在 UI 或 API 中认证术语 | 规格版本由不同的数据库角色提出和批准，由触发器强制执行 |
| 运行形态 | Web 应用、后端、采集和 MCP 服务 | 连接到你的数据库的一个 Python 包 |

当智能体需要通过 SQL 回答业务问题时，请使用 Auto Ontology。当图谱必须只向每个用户展示其有权查看的内容，并且按其询问的时间点展示时，请使用 governed-ontology。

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
| [指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | 演练、本体规格、关系推断（`--llm-naming`、`--llm`、`--llm-propose`、不用 LLM 的 `--vector`）、命令、仪表盘、MCP |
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
