# governed-ontology

[English](https://github.com/workdd/governed-ontology/blob/main/README.md) | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | **简体中文**

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**通过 MCP 把 AI 代理连接到 PostgreSQL，代理只能看到其数据库角色可读的内容。** 一条命令就把模式变成受治理的图谱：每个节点谁可以看到，在任意日期是什么样子，每次变更由谁批准。

## 能防止什么，能节省什么

| | 没有它 | 有了它 | 查看 |
| --- | --- | --- | --- |
| 按角色的访问控制 | 只在 Apache AGE 的标签表上启用行级安全时，[5 类 Cypher 查询中有 4 类](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)会返回该角色无权读取的数据 | 5 类全部被拦截或拒绝。示例商店的审计：[16 项探测中 0 项泄漏](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes) | [Access](https://workdd.github.io/governed-ontology/demo/#access) |
| 定时加载 | 每次加载都覆盖上一次，过去报告的依据随之消失；或者为每个日期保存一份完整副本 | 过去的日期仍可查询：8 次加载中，[检查的每个时间点都与源数据副本一致](https://github.com/workdd/governed-ontology/pull/204)（3 个角色）。订单、支付、评价各变 1% 的加载[只为 133 MB 的图谱增加 1.7 MB](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#keeping-and-reading-past-instants)，没有变化时为 0 MB | [Loads](https://workdd.github.io/governed-ontology/demo/#loads) |

**[在线演示](https://workdd.github.io/governed-ontology/demo/)**：同一个图谱在不同角色和日期下的样子。

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="同一条 Cypher 查询对 sales_north 返回不同的行，对 support 被拒绝，加上 as_of 则返回一月份的名称" width="100%"></p>

## 与 NVIDIA Auto Ontology 的对比

Auto Ontology 起草语义层，并通过 SQL 回答问题；governed-ontology 控制图谱中谁能看到什么、以哪个时间点为准，以及由谁批准。

| 70 个删除了外键的公开 [BIRD](https://bird-bench.github.io/) 数据库 | governed-ontology | Auto Ontology |
| --- | --- | --- |
| 找到的键（共 637 个） | 418 个（66%） | 303 个（48%） |
| LLM 调用 | 70 次 | 2,770 次 |

Auto Ontology 的调用还会生成术语和描述，因此调用次数比较的是成本，而不是相同的工作。每个工具各运行一次，Auto Ontology 使用的是 v1.4.0 之前的提交。

**[测量结果、图表和要点对照](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.zh-CN.md)**（[在网站上查看](https://workdd.github.io/governed-ontology/comparison-auto-ontology.zh-CN.html)），[英文完整对比](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md)

## 快速开始

### 1. 用示例数据先看一看

只需要 Docker。运行后打开它输出的链接。

```bash
git clone https://github.com/workdd/governed-ontology.git
cd governed-ontology
docker compose up
```

### 2. 连接自己的数据库

[uv](https://docs.astral.sh/uv/) 无需安装本包即可运行，并自带合适的 Python。应用会询问连接信息，展示谁能读到什么，然后构建图谱（[详情](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#start-on-your-own-machine)）。

```bash
uvx governed-ontology start
```

要连接代理，请用命令构建图谱并添加 MCP 服务器：

```bash
uvx governed-ontology quickstart --dsn postgresql://user:password@host/db --schema public --graph mygraph
claude mcp add mygraph -e ONTOLOGY_DSN='postgresql://...' -- uvx governed-ontology mcp --graph mygraph --allow-propose
# 然后在 Claude Code 中提出：fill in the descriptions for mygraph
```

`quickstart` 会输出填好的 `claude mcp add` 命令，该命令以已安装 `governed-ontology` 为前提。使用 uv 时，请像上面那样在 `governed-ontology mcp` 前加上 `uvx`。

- **数据库：** 普通 PostgreSQL 即可，无需扩展。登录账号需要能创建模式和角色（角色也可用 `--approver` 指定）。安装了 Apache AGE 扩展时，构建图谱需要超级用户，读取则不需要。
- **读者：** 对表拥有 `SELECT` 权限的角色。
- **API 密钥：** 不需要。由你自己的代理提出描述，由人来批准。如果希望在 `quickstart` 期间由模型撰写，请设置 `ANTHROPIC_API_KEY`；要使用任何兼容 OpenAI 的端点（包括本地运行的），请设置 `ONTOLOGY_LLM_ENDPOINT` 和 `ONTOLOGY_LLM_MODEL`（[详情](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#which-model-writes-the-descriptions)）。

### 3. 供团队使用

- **容器镜像：** `docker pull ghcr.io/workdd/governed-ontology`，然后[为团队打开应用](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team)，每人以自己的角色查看。
- **Helm chart：** [`charts/governed-ontology`](https://github.com/workdd/governed-ontology/tree/main/charts/governed-ontology) 在 Kubernetes 上运行应用、REST API 和定时加载（[配置项与示例](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm)）。

### 其他安装方式

```bash
pip install governed-ontology
```

需要 Python 3.11 或更高版本：在更低的版本上，pip 只会提示 `No matching distribution found`。安装后，上面的命令无需 `uvx` 即可运行。

## 按目的选择

试用时只需 `quickstart`。需要时再打开对应的行。

| 目的 | 做法 | 文档 |
| --- | --- | --- |
| 只用 PostgreSQL | 无需选择。有 Apache AGE 扩展时用 Cypher 查询，没有时用只读 SQL | [图存储](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md#图存储)、[Without AGE](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql) |
| 使用 Neo4j | 规格中写 `store: neo4j`。仅支持 Enterprise | [Neo4j Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise) |
| 使用 Memgraph | 规格中写 `store: memgraph`。仅支持 Enterprise，访问控制到标签级别，只能查询当前图谱 | [Memgraph Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise) |
| 源数据库是 MariaDB 或 MySQL | `pip install 'governed-ontology[mariadb]'`，再用 `--source mysql://...` | [源数据库](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md#源数据库)、[MariaDB and MySQL sources](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources) |
| 没有声明外键的旧数据库 | `init --llm-naming`（Claude 读取命名约定），或不用 LLM 的 `init --vector` | [Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations)、[`--vector`](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#vector-candidates-no-llm) |
| 查询过去的时间点 | 当时有效的内容用 `as_of`，当时已加载的内容用 `known_at` | [保留并查看过去的时间点](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md#保留并查看过去的时间点), [Access and versions](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#access-and-versions-at-a-glance) |
| 变更需要审批 | 与真正的审核人一起逐步执行 `init`、`propose`、`approve`、`apply`、`load` | [逐步执行](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md#在自己的数据库上逐步执行) |
| 团队或服务共同使用 | 用 `start --tokens` 打开应用，用 `mcp --http` 服务智能体，每人凭自己的密钥以自己的角色查看；REST 用 `api` | [为团队打开应用](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team)、[Team server](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#one-server-for-a-team-http)、[REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api) |
| 定时加载与管理 | 由 cron、systemd 或 Helm chart 按每个图谱各自的周期执行 `load`。下次运行、新鲜度、耗时和失败记录在 `dashboard` 与 `load-history` 中查看 | [定时加载与管理](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md#定时加载与管理)，[示例页面（示例数据）](https://workdd.github.io/governed-ontology/demo/#loads) |
| 部署 | 容器镜像，以及用于应用、REST API 和定时 `load`、`status`、`audit` 的 Helm chart | [Deploy](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm)、[Commands](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#commands) |

**状态：alpha。** 在 CI 中于 PostgreSQL 16 与 AGE 1.6.0，以及不含 AGE 的 PostgreSQL 17 上测试。超级用户、表的所有者以及 `vle_roles` 中的角色可以看到整个图谱，读者仍能看到标签名等目录元数据：[威胁模型](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)。如发现绕过方法，请参阅 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)。

## 文档

| | |
| --- | --- |
| [中文指南](https://github.com/workdd/governed-ontology/blob/main/docs/guide.zh-CN.md) | 逐步执行、存储、源数据库、功能、访问权限与版本图示 |
| [完整指南（英文）](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | 演练、本体规格、关系推断、命令、仪表盘、MCP、REST、部署 |
| [访问控制与版本管理（英文）](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | 普通 RLS 遗漏的每条 Cypher 路径、如何收回访问权限、治理规则、架构、限制 |
| [演示](https://github.com/workdd/governed-ontology/tree/main/demos) | 各存储上的商店，以及继承文档权限的分块 |
| [智能体技能](https://github.com/workdd/governed-ontology/tree/main/skills) | 用于 Claude Code 的 `governed-ontology-build`、`governed-ontology-describe` 和 `governed-ontology-query` |
| [基准测试（英文）](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | BIRD 对比如何运行和评分 |
| [设计笔记](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | 韩文 |

## 开发

```bash
uv sync
uv run pytest        # 集成测试会在 Docker 中启动 apache/age:release_PG16_1.6.0
```

## 许可证

Apache-2.0
