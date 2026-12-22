# 指南

[English](guide.md) | [한국어](guide.ko.md) | **简体中文**

本页用中文介绍存储、源数据库和逐步执行。命令和选项的完整说明在英文 [Guide](guide.md) 中，可从页末的表格直接进入。返回 [README](../README.zh-CN.md)。

## 在自己的数据库上逐步执行

`quickstart` 一次执行所有这些步骤。它根据模式和授权起草规格，以单独的审批角色批准版本 1，应用访问策略，加载数据，并输出一条以可读标签最多的读者角色连接的 `claude mcp add` 命令。运行 `governed-ontology start` 则可在浏览器中完成同样的事：先展示谁能读到什么，然后再构建。面向团队时，用 `start --tokens` 打开同一个应用：每人用自己的密钥登录，只看到自己的角色能看到的内容（[详情](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team)）。在其他人依赖这张图之前，请把 `governance.approvers` 改为真正的审核人。

供他人使用的图，请逐步执行：

```bash
pip install governed-ontology
ant auth login                                  # 或设置 ANTHROPIC_API_KEY：用于 --llm-naming 和描述草稿，也可换成其他模型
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

使用合成商店数据库的五分钟演练见[英文指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes)。

## 功能

**状态：alpha。** 每个版本都在 CI 中于 PostgreSQL 16 与 AGE 1.6.0 上测试，plain 存储另在不含 AGE 的 PostgreSQL 17 上测试。读者角色无论用哪种 Cypher 形式都无法读取隐藏的行、边或路径，也无法通过报错推断隐藏的值。但 PostgreSQL 向所有角色公开的目录元数据仍然可见：大致行数、标签名、策略内容和角色名。超级用户、表的所有者以及 `vle_roles` 中的角色被信任可查看整个图谱。`init` 的 LLM 选项仍处于实验阶段。详见[威胁模型](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)；如发现绕过方法，请参阅 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)。

**范围。** 把关系型数据投影为受治理的图谱：表和键成为标签和边，访问权限、历史和变更审批随之而来。在这一映射之上，它还保存标签的含义以及基于标签定义的业务术语：由 LLM 起草，与规格的其他部分一起审批；每个角色只能拿到自己可读标签的含义。类层次、公理等本体约束不在建模范围内。

| | |
| --- | --- |
| **从源数据生成本体** | 表成为顶点标签，外键成为边标签，源数据库的 `SELECT` 授权成为每个标签的读者。 |
| **无人声明的关系** | 没有外键却引用另一张表的列，按模式自身的命名约定（由 Claude 读取一次或由你编写）找出并用数据确认；名称看不出含义的列可以交给 Claude 判定。每条推断出的边都带着证据进入审核。 |
| **继承文档权限的分块** | `row_acl: {from: EDGE}` 让检索分块通过边继承其来源文档的访问权限，并保留历史：文档被共享后，其分块从那一刻起随之可见。[示例](https://github.com/workdd/governed-ontology/tree/main/demos/notes) |
| **在每条 Cypher 路径上都成立的访问控制** | 生成的行级安全覆盖带标签和不带标签的匹配、边及其两端顶点，并拒绝执行会忽略 RLS 的 AGE 函数。源数据中的某一列可以决定每一行由哪个角色可见。 建立索引后，在 2,000 个客户和 10,000 个订单上，读者查询单个客户只需 5 ms（[限制](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#limits)）。 |
| **任意时间点** | 每次加载都把发生变化的顶点和边保存为新版本；若标签指定了源表的变更时间列（如 `updated_at`），版本从该时间开始。只需一个设置 `governed_ontology.as_of`，所有查询都变成对过去的查询。 |
| **经过批准的本体变更** | 新的本体版本需要提出、由他人批准并认证后才能应用。这由 PostgreSQL 强制执行，而不是客户端。 |
| **随权限而定的含义** | `init` 起草描述、同义词以及“月收入”之类的业务术语，优先使用列注释，其余由所配置的模型起草（Claude，或任何兼容 OpenAI 的端点，包括本地运行的）。没有模型也能建图，你自己的智能体可以通过 MCP 提出描述。它们随规格一起审批；数据库只把可读标签的描述、以及所涉标签全部可读的术语交给每个角色。 |
| **泄露审计** | `audit` 以每个角色的身份查询图谱，与已批准规格允许的范围比较，并报告规格中未列出的授权。 |

## 图存储

图谱可以放在 Apache AGE 中（用 Cypher 查询），也可以放在普通 PostgreSQL 表中（用只读 SQL 以及邻居、路径查询）。普通 PostgreSQL 存储不需要任何扩展，因此也能用于无法安装 AGE 的托管 PostgreSQL 服务。两者使用相同的 spec、审批、行级安全、历史和 audit；没有 AGE 的数据库无需任何配置即使用普通存储（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql)）。图谱也可以放在 Neo4j Enterprise 中：访问由 Neo4j 自身的权限强制执行，审批、加载记录和角色成员关系仍留在 PostgreSQL（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise)）。图谱也可以同样放在 Memgraph Enterprise 中，访问控制只到标签级别（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise)）。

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

## 源数据库

`init`、`grants`、`load` 和 `simulate` 读取的关系型源可以是 PostgreSQL，也可以是 MariaDB/MySQL；图谱仍放在上面的某个存储中。

| 源 | `--source` | 读者来自 | CI 测试 |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | 表 ACL（`SELECT` 授权） | PostgreSQL 16 和 17 |
| MariaDB、MySQL | `mysql://user:password@host:3306/database`，需要 `pip install 'governed-ontology[mariadb]'` | `mysql.tables_priv`、`mysql.db`、`mysql.columns_priv`：需授予登录账号对这些表的 `SELECT`，否则读者被报告为未确认，`load` 也不会据此撤销权限 | MariaDB 11.4；MySQL 使用相同的驱动和目录，CI 中未运行 |

在 MariaDB 中，数据库相当于 schema（`--schema` 默认为 DSN 中的数据库），授权对象的主机部分会被去掉（`'alice'@'%'` 即角色 `alice`，图数据库中须有同名角色），关系候选按图键的方式做区分大小写的精确比较（[指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources)）。

## 为什么要生成访问策略

只在 AGE 的标签表上开启行级安全是不够的。在 PostgreSQL 16 和 AGE 1.6.0 上实测，无权查看某行的角色仍可以通过以下路径访问到它：

- **不带标签的 `MATCH (n)`。** 它读取父表 `_ag_label_vertex`，标签表上的策略在这里不生效。
- **`MATCH ()-[e]->()`。** 它读取父边表，一端被隐藏的边仍会返回该顶点的 id。
- **变长路径和图统计**（`[*2]`、`vertex_stats`、`age_graph_stats`）。它们读取 AGE 的全局图缓存，该缓存忽略行级安全，因此路径会穿过隐藏的顶点。AGE master 已在 [apache/age#2561](https://github.com/apache/age/pull/2561) 中修复，但尚未包含在任何发布版本中（1.8.0 及更早版本均未包含）。

governed-ontology 生成策略封住前两条路径，收回第三条路径背后函数的执行权限，并由 `audit` 以已批准规格中的每个读者角色查询图谱，与规格允许的范围比对（其他角色用 `--role` 添加）。测量结果：[为什么要生成访问策略](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)。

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
  vt -- "是" --> then{"过去的行：当时和现在的权限是否都允许（标签读取者、行 ACL）？"}
  then -- "否" --> hide4["隐藏该行：权限是后来授予的，或之后已收回"]
  then -- "是，或是当前行" --> edge{"该行是边吗？"}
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
  class deny1,deny2,hide1,hide2,hide3,hide4 block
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

## 定时加载与管理

governed-ontology 自身不会启动加载：由 cron、systemd 定时器、工作流工具或 Kubernetes CronJob 执行 `load`。它记录每次运行，并按图谱显示周期是否得到遵守。

### 使用 Helm

每个图谱一组 CronJob，适用于任何存储。

```bash
kubectl create secret generic graph-secrets \
  --from-literal=LOAD_DSN=postgresql://graph_owner:...@db/app --from-literal=ONTOLOGY_SOURCE_DSN=postgresql://... \
  --from-literal=GOVERNED_ONTOLOGY_NEO4J_USER=neo4j --from-literal=GOVERNED_ONTOLOGY_NEO4J_PASSWORD=...
```

```yaml
# values.yaml
existingSecret: graph-secrets
timeZone: Asia/Seoul            # 用于所有 schedule；留空则按集群时区，多为 UTC
load: {enabled: true}
status: {enabled: true}         # 图谱过期时 Job 失败，可接入告警
graphs:
  - name: shopgraph             # AGE 或普通 PostgreSQL：无需其他设置
    load: {schedule: "0 * * * *", maxAge: 2h}
    status: {schedule: "30 * * * *", maxAge: 2h}
  - name: supplygraph           # store: neo4j
    load: {schedule: "0 2 * * *", maxAge: 26h}
    neo4j: {uri: "neo4j+s://graph.example:7687", database: supply}
  - name: partsgraph            # store: memgraph
    load: {schedule: "30 3 * * 0", maxAge: 8d}
    status: {schedule: "0 6 * * 0", maxAge: 1d}
    memgraph: {uri: "bolt+s://graph.example:7687"}
    existingSecret: parts-secrets   # 自己的 DSN 及 GOVERNED_ONTOLOGY_MEMGRAPH_USER、_PASSWORD
```

```bash
helm install graphs charts/governed-ontology -f values.yaml --set api.enabled=false
```

条目中未写的值取自 chart 的同名设置。只有一个图谱时，`graphs` 留空，设置 `graph` 与 `load.schedule`；使用 Neo4j 或 Memgraph 时再设置 `neo4j.uri` 或 `memgraph.uri`。`maxAge` 应为周期加上一次加载的耗时，否则每次加载期间都会显示为过期。

### 使用 cron、systemd 或自己的 CronJob

```bash
# cron: every night at 2:00, then check at 3:00 that it ran
0 2 * * * flock -n /tmp/shopgraph.load governed-ontology load --graph shopgraph --scheduled-by "0 2 * * *" --time-zone Asia/Seoul --max-age 26h
0 3 * * * governed-ontology status --graph shopgraph --max-age 1d || alert "shopgraph is stale"
```

`--scheduled-by`、`--time-zone`（默认 UTC）和 `--max-age` 不会安排任何任务，只随运行一起记录，用来判断下次运行、错过的运行和过期数据。重复加载时不要传 `--as-of`。

```ini
# /etc/systemd/system/shopgraph-load.service
[Service]
Type=oneshot
# ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN; Neo4j 还需 GOVERNED_ONTOLOGY_NEO4J_URI、_USER、_PASSWORD
EnvironmentFile=/etc/governed-ontology/shopgraph.env
ExecStart=/usr/local/bin/governed-ontology load --graph shopgraph --scheduled-by "0 2 * * *" --max-age 26h

# /etc/systemd/system/shopgraph-load.timer
[Timer]
OnCalendar=*-*-* 02:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

```yaml
apiVersion: batch/v1
kind: CronJob
metadata: {name: shopgraph-load}
spec:
  schedule: "0 2 * * *"
  timeZone: Asia/Seoul
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 1
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: load
              image: ghcr.io/workdd/governed-ontology:0.19.0
              args: [load, --graph, shopgraph, --scheduled-by, "0 2 * * *", --time-zone, Asia/Seoul, --max-age, 26h]
              envFrom: [{secretRef: {name: shopgraph-load}}]   # ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN, GOVERNED_ONTOLOGY_NEO4J_*
```

### 在仪表盘中查看

```bash
governed-ontology dashboard --dsn "$ONTOLOGY_DSN" --graph shopgraph   # http://127.0.0.1:8765/#loads
governed-ontology load-history                                         # 在终端查看同样的内容
governed-ontology load-history --graph shopgraph --failed              # 只看失败
```

可在[在线演示](https://workdd.github.io/governed-ontology/demo/#loads)中查看用示例数据绘制的页面。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-loads.png" alt="示例数据的 Loads 页面：四个图谱的状态、周期与下次运行；下方是每次运行的耗时柱状图，失败为红色，并列出错误" width="100%"></p>

| 项目 | 含义 |
| --- | --- |
| Data | `fresh`（绿）：最近一次成功在 `--max-age` 之内。`stale`（红）：更早，或从未成功。`unknown`：没有记录标准，可用 `dashboard --max-age 1d` 指定 |
| missed a run | 超过预定时间 10 分钟仍没有运行记录 |
| Schedule、Next run | 最近一次定时运行通过 `--scheduled-by` 记录的周期，以及由此算出的下次时间 |
| 柱状图 | 每次运行的耗时。失败与中断为红色并带 ✕ |
| Failures、Latest runs | 失败原因、读取的源行数、新建与关闭的版本数、由谁启动（cron、manual） |

- **记录**：每次执行 `load` 都会在 `governed_ontology.load_run` 中留下一行，失败的和被强制终止的（`interrupted`）也不例外。无法连接图数据库，或调度器没有启动命令时不会有记录，会显示为错过的运行。
- **权限**：错误信息可能包含源表名称，因此只有执行加载的账号（表的所有者）、超级用户和该图谱的审批人可以查看。只读图谱的角色看不到。
- **只读**：页面不能启动加载。
- **监控**：告警请用 `status --max-age`，过期时退出码为 1。
- **周期下限**：每次加载都会读取整个源库，只写入变化的部分。周期应长于一次加载的耗时。

## 保留并查看过去的时间点

如果不知道以后需要哪一天的数据，就按周期加载。每次加载都是一个可以再次查看的时间点，直到用 `prune` 删除。

```bash
governed-ontology timeline --graph shopgraph                           # 按时间倒序列出加载、审批和标记
governed-ontology tag january-close --graph shopgraph --as-of 2026-01-31 --note "month-end report"
governed-ontology changes --graph shopgraph --from january-close --to 2026-04-01   # 两个时间点之间的新增、删除和变化；省略 --to 即现在
governed-ontology metric METRIC --graph shopgraph --as-of january-close  # 日期或标记名
governed-ontology snapshot --graph shopgraph --as-of 2026-01-31 --target shopgraph_jan   # 独立副本，不受 prune 影响
governed-ontology prune --graph shopgraph --keep-all 7d --keep-daily 90d --keep-monthly forever   # 预览；加 --yes 才删除
```

`timeline` 把可以回看的时间点放在一个列表中：CLI、MCP 工具 `timeline`、REST `GET /v1/timeline` 和仪表盘底部的时间线。在仪表盘移动时间线上的手柄，会画出 View as 中所选角色在该时间点能看到的图谱；按 Compare，两个时间点的差异会标在图谱上。查询时，把时间或标记名传给 MCP、REST 工具的 `as_of` 或 CLI 的 `--as-of`；在 SQL 中设置 `governed_ontology.as_of`。

- **加载周期就是时间分辨率**：查询两次加载之间的时间点，得到的是前一次加载读到的内容。其间改过又改回的值不会保留。
- **存储空间**：只写入新增和变化的行，以及变化顶点所连的边。在 480,500 个顶点和边（AGE，133 MB）的合成商店上，没有变化时增加 0 MB；订单、支付、评价各变 1% 时增加 1.7 MB（1.3%）；被 130,000 条边指向的 500 个商品全部变化时增加 48 MB（36%）。
- **标记（tag）**：给一个时间点命名，并让 `prune` 保留它。由加载账号和该图谱的审批人创建和删除。不复制数据。
- **比较两个时间点**：`changes` 列出两个时间点之间新增、删除和变化的顶点与边，给出每个标签的数量以及属性的旧值和新值。MCP 工具 `changes`、REST `GET /v1/changes?from=...&to=...` 和仪表盘时间线上的 Compare 结果相同。每个时间点都按其自身的权限读取：移入你所在区域的客户显示为新增，不会透露原来的区域。在其中一个时间点无法读取的标签不参与比较，只在 `not_compared` 中列出名称。比较本体版本请用 `diff`。
- **保留策略**：`--keep-all 7d` 保留最近 7 天的每次加载，`--keep-daily 90d` 在此之前每天保留最后一次，`--keep-monthly forever` 再往前每月保留最后一次。也可以用 `--before` 指定一个截止时间。标记的时间点、最后一次加载和当前行始终保留。不加 `--yes` 时只显示会保留和会受影响的加载。
- **清理之后**：缺行的时间点在 `timeline` 中显示为 thinned，MCP 与 REST 的回答会带有 `warning`，并给出最近的完整加载；`neighbors` 和 `snapshot` 会拒绝。直接发给数据库的 SQL 没有警告。
- **权限**：过去的行只有在当时和现在的权限都允许时才可见。标签看当时加载所用规范版本的读取角色和现在的授权；行看当时版本的权限值和该行最新版本的权限值。角色成员关系按当前值判断，因为 PostgreSQL 不保存其历史。
- **与 0.17.0 及之前的区别**：以前只看现在的标签授权和当时的行权限值，因此已收回的权限在过去的时间点仍然开放。升级后请对每个图谱运行一次 `apply --reapply`，已有的历史也会按新规则处理。没有恢复旧行为的设置。
- **snapshot 的权限**：副本保持创建当天的策略。之后从图谱中移除的角色仍能读取副本，需要在副本上单独撤销，或删除副本。

## 在 LLM 智能体中使用

`governed-ontology mcp` 为 Claude Code、Claude Desktop、Cursor 或任何 MCP 客户端提供图谱。它以一个数据库用户登录且从不切换角色，因此限制在 PostgreSQL 中，而不在提示词里：即使智能体被诱导去查询隐藏的行，也会和该用户一样得到权限错误或空结果。查询是只读 Cypher，`as_of` 让智能体可以回答过去的问题。配置方法：[在智能体中使用](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp)。

## 演示

**[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/demo/)** 展示一个加载了十二次的合成市场的图谱，可以切换角色和日期查看，并附有简短导览。下图中的小商店在 [workdd.github.io/governed-ontology/demo/shop/](https://workdd.github.io/governed-ontology/demo/shop/)。每次推送到 main 时，CI 都会在全新的 PostgreSQL 和 AGE 上重新生成两者。

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="sales_north、sales_south、finance、support 四栏各自看到同一商店图谱的不同部分" width="100%"></a></p>

更多演示，均使用合成数据、一条 Docker 命令即可运行：普通 PostgreSQL、Neo4j Enterprise 和 Memgraph 上的商店，以及继承文档权限的分块。**[全部演示及运行方法](https://github.com/workdd/governed-ontology/tree/main/demos)**

## 英文指南目录

| | |
| --- | --- |
| [The ontology spec](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#the-ontology-spec) | 规格格式、行 ACL、多个模式、重新起草 |
| [Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations) | 查找未声明的关系：`--llm-naming`、`--naming`、`--llm-propose`、`--llm`、`--vector` |
| [Meaning and terms](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#meaning-and-terms) | 描述、业务术语、规则、指标 |
| [Commands](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#commands) | 全部命令与定时加载 |
| [Dashboard](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#dashboard) | 仪表盘与演示场景 |
| [MCP](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp) | 连接智能体、团队 HTTP 服务器 |
| [REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api) | 在服务中使用 |
| [Deploy](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm) | 容器镜像与 Helm chart |
