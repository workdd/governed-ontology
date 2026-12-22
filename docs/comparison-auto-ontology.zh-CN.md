# governed-ontology 与 NVIDIA Auto Ontology

[English](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md) | [한국어](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md) | **简体中文**

本页包含关系发现的测量结果和要点对照。用途、访问、历史、审批、LLM 使用、各自的长处以及结合使用的方法，见[英文完整对比](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md)。

## 关系发现（BIRD）

两个工具都能发现模式中未声明的关系，因此我们在这一点上进行了测量：70 个公开的 [BIRD](https://bird-bench.github.io/) 数据库（dev 10 个，train 60 个），删除其外键并作为标准答案（637 个列对），所有 LLM 调用都使用同一个 Claude 模型。

![70 个 BIRD 数据库中的 637 个声明键：governed-ontology 找到 418 个，Auto Ontology 找到 303 个；LLM 调用 70 次对 2,770 次](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg)

- 在 637 个声明的键中，governed-ontology 找到 418 个（66%），Auto Ontology 找到 303 个（48%）。两者都找到 249 个，只有 governed-ontology 找到 169 个，只有 Auto Ontology 找到 54 个，两者都漏掉 165 个。
- 精确率：93% 对 89%（错误的边 31 条和 37 条）。部分错误的边是实际存在但 BIRD 未声明的引用，例如 `tags.wikipostid -> posts.id`。
- LLM 调用：70 次对 2,770 次；耗时 12 分钟对 152 分钟。Auto Ontology 的调用还会生成术语、指标和描述；governed-ontology 用 `--llm-describe` 生成这些，自 0.6.0 起默认开启；本次对比未使用它。

![每个数据库的召回率：governed-ontology 更高 31 个，相同 30 个，Auto Ontology 更高 9 个](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg)

- 按数据库看，governed-ontology 找到更多键的有 31 个，Auto Ontology 有 9 个，相同的有 30 个。
- governed-ontology 落后的键，大多指向非主键或唯一键的列（governed-ontology 只连接到这两种键）、是复合键，或者列名带有本表名，例如 `c_nationkey -> n_nationkey`。案例和每个数据库的结果：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

把同一比较画成 codebase_community 的图（所有数据库：[bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)）：

![codebase_community 表图，每个键按哪个工具找到着色](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg)

- 指向 `users` 的键两个工具都找到了。指向 `posts` 的键中，Auto Ontology 漏掉了包括自引用 `posts.parentid` 在内的 4 个；governed-ontology 找到全部 13 个。
- 其他方法（基于 10 个 dev 数据库）：每张表调用一次的 `--llm-propose`（68 次）多找到一个键；加上 LLM 判定（`--llm`）多调用 367 次，找到的键相同（[bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)）。
- 在 [#38](https://github.com/workdd/governed-ontology/issues/38) 之后测量，代码中没有命名规则。dev 的 Auto Ontology 结果是之前的运行；train 使用同一个 Auto Ontology 提交运行。请把 recall 视为偏乐观的数值：BIRD 的列名比大多数遗留模式更规整。命名约定步骤是在 10 个 dev 数据库上的早期测量之后设计的；60 个 train 数据库在这次测量之前没有使用过。

方法、注意事项和复现命令：[bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)。

## 要点对照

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
