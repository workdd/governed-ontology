# governed-ontology

[English](https://github.com/workdd/governed-ontology/blob/main/README.md) | **한국어** | [简体中文](https://github.com/workdd/governed-ontology/blob/main/README.zh-CN.md)

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**AI 에이전트를 MCP 로 PostgreSQL 에 연결해도, 에이전트는 자기 DB 역할이 읽을 수 있는 것만 봅니다.** 명령 하나, `governed-ontology quickstart` 가 스키마를 설명과 업무 용어가 붙은 그래프로 만들어 승인하고 적재한 뒤 `claude mcp add` 줄을 출력합니다.

**관계형 데이터베이스로 [Apache AGE](https://age.apache.org/) 또는 확장 없는 일반 PostgreSQL 위에 온톨로지 그래프를 만들고, 그 그래프를 통제합니다.** 노드마다 누가 볼 수 있는지, 특정 날짜에 그래프가 어떤 모습이었는지, 변경마다 누가 승인했는지를 관리합니다.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="같은 Cypher 쿼리가 sales_north 에는 다른 행을 돌려주고, support 에는 거부되며, as_of 를 주면 1월의 이름을 돌려준다" width="100%"></p>

**[라이브 데모](https://workdd.github.io/governed-ontology/)**: 권한과 시점 시나리오를 대시보드로 봅니다. CI 가 실제 PostgreSQL 에서 만듭니다.

**상태: 알파.** 모든 릴리스를 CI 에서 PostgreSQL 16, AGE 1.6.0 으로 검증하고, plain 저장소는 AGE 없는 PostgreSQL 17 로도 검증합니다. 읽기 역할은 어떤 형태의 Cypher 로도 숨은 행, 엣지, 경로에 닿을 수 없고, 에러를 이용해 숨은 값을 알아낼 수도 없습니다. 다만 PostgreSQL 이 모든 역할에 보여 주는 카탈로그 메타데이터, 즉 대략의 행 수, 라벨 이름, 정책 내용, 역할 이름은 보입니다. superuser, 테이블 소유자, `vle_roles` 의 역할은 그래프 전체를 볼 수 있는 신뢰 대상입니다. `init` 의 LLM 옵션은 실험 단계입니다. 자세한 내용은 [위협 모델](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)에 있고, 우회 방법을 찾았다면 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)를 보세요.

**범위.** 관계형 데이터를 권한이 걸린 그래프로 옮기는 도구입니다. 테이블과 키는 라벨과 엣지가 되고, 접근 권한, 이력, 변경 승인이 함께 따라옵니다. 이 매핑 위에 라벨의 의미와 라벨로 정의한 업무 용어를 함께 둡니다. LLM 이 초안을 쓰고 스펙의 다른 부분과 같이 승인을 거치며, 역할마다 읽을 수 있는 라벨의 의미만 받습니다. 클래스 계층이나 공리 같은 온톨로지 제약은 모델링하지 않습니다.

**그래프 저장소.** 그래프는 Apache AGE(Cypher 로 조회)나 일반 PostgreSQL 테이블(읽기 전용 SQL 과 이웃, 경로 조회)에 둡니다. 일반 PostgreSQL 저장소는 확장이 필요 없어서 AGE 를 설치할 수 없는 관리형 PostgreSQL 서비스에서도 쓸 수 있습니다. 두 저장소 모두 같은 spec, 승인, 행 수준 보안, 이력, audit 을 씁니다. AGE 가 없는 DB 에서는 따로 설정하지 않아도 일반 PostgreSQL 저장소를 씁니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql)). 그래프를 Neo4j Enterprise 에 둘 수도 있습니다. 이때 접근은 Neo4j 자체 권한이 강제하고, 승인, 적재 기록, 역할 멤버십은 PostgreSQL 에 남습니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise)). Memgraph Enterprise 에도 같은 방식으로 둘 수 있으며, 접근 제어는 라벨 단위까지입니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise)).

| 저장소 | 조회 | 접근을 강제하는 곳 | `as_of`, `known_at` |
| --- | --- | --- | --- |
| Apache AGE | Cypher | PostgreSQL 행 수준 보안 | 지원 |
| 일반 PostgreSQL | 읽기 전용 SQL, 이웃, 경로 | PostgreSQL 행 수준 보안 | 지원 |
| Neo4j Enterprise 5.26 | Cypher | Neo4j 라벨, 속성 권한 | 지원: 시점마다 그 시점의 그래프 사본을 처음 조회할 때 만들어 읽습니다 |
| Neo4j Community | 미지원 | 없음: Community 는 역할이 없어 독자를 서로 분리하지 못합니다. `apply` 가 거부합니다 | |
| Memgraph Enterprise 3.15 | Cypher, `CALL` 제외 | Memgraph 라벨, 엣지 타입 권한. 행 ACL 없음. 이 프로젝트가 실측하지 못함(라이선스). `apply` 가 사용 전에 사용자 인스턴스에서 모든 독자를 탐침 | 미지원: 현재 그래프만 |
| Memgraph Community | 미지원 | 없음: 라이선스 키 없이는 권한과 대행이 없습니다. `apply` 가 거부합니다 | |
| SQL Server 2022 그래프 테이블 | 미지원 | 행 수준 보안은 있지만, 독자가 자기 `WHERE` 절의 오류로 숨긴 행의 값을 알아낼 수 있습니다([조사 결과](https://github.com/workdd/governed-ontology/blob/main/docs/sqlserver.md)) | |

Neo4j 와 Memgraph 지원은 Enterprise 기준입니다. 두 제품의 Community 판은 역할 격리를 제공하지 않습니다.

**원본.** `init`, `grants`, `load`, `simulate` 이 읽는 관계형 원본은 PostgreSQL 이나 MariaDB/MySQL 입니다. 그래프는 위 저장소 중 하나에 둡니다.

| 원본 | `--source` | 읽기 권한(readers)을 가져오는 곳 | CI 시험 |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | 테이블 ACL (`SELECT` 권한) | PostgreSQL 16, 17 |
| MariaDB, MySQL | `mysql://user:password@host:3306/database`, `pip install 'governed-ontology[mariadb]'` 필요 | `mysql.tables_priv`, `mysql.db`, `mysql.columns_priv`. 접속 계정에 이 표의 `SELECT` 를 주지 않으면 readers 를 확인할 수 없다고 알리고, `load` 는 그 결과로 권한을 회수하지 않습니다 | MariaDB 11.4. MySQL 은 같은 드라이버와 카탈로그를 쓰지만 CI 에서 돌리지 않습니다 |

MariaDB 에서는 데이터베이스가 스키마 역할을 합니다(`--schema` 기본값은 DSN 의 데이터베이스). 권한 대상의 호스트는 버립니다(`'alice'@'%'` 는 역할 `alice` 이고, 그래프 DB 에 같은 이름의 역할이 있어야 합니다). 관계 후보는 그래프 키처럼 대소문자를 구분해 정확히 비교합니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources)).

## 필요한 이유

AGE 라벨 테이블에 행 수준 보안을 켜는 것만으로는 부족합니다. PostgreSQL 16, AGE 1.6.0 에서 측정해 보면, 볼 권한이 없는 행에 다음 경로로 닿을 수 있습니다.

- **라벨 없는 `MATCH (n)`.** 부모 테이블 `_ag_label_vertex` 를 읽는데, 여기에는 라벨 테이블의 정책이 적용되지 않습니다.
- **`MATCH ()-[e]->()`.** 부모 엣지 테이블을 읽고, 한쪽 끝이 숨겨진 엣지도 그 버텍스의 id 를 돌려줍니다.
- **가변 길이 경로와 그래프 통계** (`[*2]`, `vertex_stats`, `age_graph_stats`). AGE 의 전역 그래프 캐시를 읽는데, 이 캐시는 행 수준 보안을 무시하므로 경로가 숨은 버텍스를 지나갑니다. AGE master 는 [apache/age#2561](https://github.com/apache/age/pull/2561) 로 고쳤지만, 아직 어느 릴리스에도 들어가지 않았습니다(1.8.0 까지 해당).

governed-ontology 는 앞의 두 경로를 막는 정책을 생성하고, 세 번째 경로의 함수는 실행 권한을 회수합니다. `audit` 는 승인된 스펙의 읽기 역할마다 그래프를 조회해 스펙이 허용하는 범위와 비교합니다. 다른 역할은 `--role` 로 추가합니다. 측정 결과: [접근 정책을 생성하는 이유](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)

## 하는 일

| | |
| --- | --- |
| **원본에서 온톨로지 생성** | 테이블은 버텍스 라벨, 외래 키는 엣지 라벨이 되고, 원본의 `SELECT` 권한이 각 라벨의 읽기 권한자가 됩니다. |
| **선언되지 않은 관계** | 외래 키 없이 다른 테이블을 참조하는 컬럼을 스키마의 명명 관례(Claude 가 한 번 읽거나 사람이 씀)로 찾고 데이터로 확인합니다. 이름만으로 알 수 없는 컬럼은 Claude 가 판정할 수 있습니다. 추론한 엣지마다 근거가 검토 단계까지 따라갑니다. |
| **문서의 권한을 따르는 청크** | `row_acl: {from: EDGE}` 로 검색용 청크가 원래 문서의 권한을 엣지를 통해 상속하고 이력도 남습니다. 문서가 공유되면 그 시점부터 청크도 따라 공개됩니다. [예제](https://github.com/workdd/governed-ontology/tree/main/demos/notes) |
| **모든 Cypher 경로에서 지켜지는 권한** | 생성된 행 수준 보안이 라벨 있는 매치와 없는 매치, 엣지와 양 끝 노드를 모두 막고, RLS 를 무시하는 AGE 함수는 실행을 거부합니다. 원본 컬럼 값으로 행마다 볼 수 있는 역할을 정할 수 있습니다. 인덱스를 만들면 고객 2,000명, 주문 10,000건에서 읽기 역할의 고객 한 명 조회가 5 ms 입니다([한계](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#limits)). |
| **어느 시점이든 조회** | 적재할 때마다 바뀐 버텍스와 엣지를 새 버전으로 남깁니다. 라벨에 `updated_at` 같은 원본 변경 시각 컬럼을 지정하면 버전이 그 시각에 시작합니다. `governed_ontology.as_of` 설정 하나로 모든 쿼리가 과거 조회가 됩니다. |
| **승인을 거친 온톨로지 변경** | 새 온톨로지 버전은 제안되고, 다른 사람이 승인해 인증된 뒤에야 적용할 수 있습니다. 클라이언트가 아니라 PostgreSQL 이 강제합니다. |
| **권한을 따르는 의미** | `init` 이 설명, 동의어, 월매출 같은 업무 용어 초안을 씁니다. 컬럼 주석이 있으면 먼저 쓰고, 나머지는 기본으로 Claude 가 씁니다(`--no-llm-describe` 로 끔). 스펙과 함께 승인되고, DB 가 역할마다 읽을 수 있는 라벨의 설명과, 가리키는 라벨을 모두 읽을 수 있는 용어만 내줍니다. |
| **유출 감사** | `audit` 가 역할마다 그래프를 조회해 승인된 스펙이 허용하는 범위와 비교하고, 스펙에 없는 권한도 보고합니다. |

## LLM 에이전트에서 쓰기

`governed-ontology mcp` 는 Claude Code, Claude Desktop, Cursor 같은 MCP 클라이언트에 그래프를 제공합니다. 데이터베이스 사용자 하나로 로그인하고 역할을 바꾸지 않으므로, 제한은 프롬프트가 아니라 PostgreSQL 에 있습니다. 에이전트가 숨은 행을 조회하도록 유도되더라도 그 사용자와 똑같이 권한 에러를 받거나 빈 결과를 받습니다. 쿼리는 읽기 전용 Cypher 이고, `as_of` 로 과거 시점도 조회합니다. 설정 방법: [에이전트에서 쓰기](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp)

## 빠른 시작

내 데이터베이스에서 명령 하나로, 스키마를 에이전트가 조회할 수 있는 그래프로 만듭니다:

```bash
pip install governed-ontology
ant auth login                                  # 또는 ANTHROPIC_API_KEY. init 이 Claude 를 호출합니다
governed-ontology quickstart --dsn postgresql://... --schema shop --graph shopgraph
```

스키마와 권한으로 스펙 초안을 만들고, 별도의 승인 역할로 버전 1을 승인하고, 접근 정책을 적용하고, 행을 적재한 뒤, reader 역할 하나로 접속하는 `claude mcp add` 명령을 출력합니다. 다른 사람이 이 그래프를 쓰기 전에 `governance.approvers` 를 실제 검토자로 바꾸세요.

다른 사람도 쓸 그래프라면 단계를 하나씩 실행합니다:

```bash
pip install governed-ontology
ant auth login                                  # 또는 ANTHROPIC_API_KEY. init 이 Claude 를 호출합니다
export ONTOLOGY_SOURCE_DSN=postgresql://...   # 관계형 원본, 읽기 전용 (MariaDB 는 mysql://...)
export ONTOLOGY_DSN=postgresql://...          # 그래프를 둘 PostgreSQL (AGE 가 있어도, 없어도 됨)
governed-ontology init --schema shop --graph shopgraph --llm-naming -o ontology.yaml   # 스키마와 권한으로 초안 생성
# ontology.yaml 편집: 제안 전에 governance.approvers (와 행 ACL) 를 정한다
governed-ontology ontology install                                                 # 거버넌스 테이블, 한 번만
governed-ontology ontology propose ontology.yaml                                   # 검토 요청 ...
ONTOLOGY_DSN=postgresql://reviewer@... \
governed-ontology ontology approve --graph shopgraph --version 1                   # ... 승인 역할이 승인
governed-ontology apply --graph shopgraph                                          # 라벨과 접근 정책
governed-ontology load  --graph shopgraph --as-of 2026-01-01                       # 버전이 붙은 행
governed-ontology audit --graph shopgraph                                          # 역할별 유출 검사
```

합성 쇼핑몰 데이터베이스로 5분 안에 따라 하는 과정은 [가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes)에 있습니다.

## 데모

**[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/)** 에서는 네 번 적재한 합성 쇼핑몰에 같은 Cypher 쿼리를 역할, `as_of`, `known_at` 별로 나란히 실행한 결과를 봅니다. main 에 푸시할 때마다 CI 가 빈 PostgreSQL 과 AGE 에서 `demos/shop/demo.sh` 를 실행해 다시 만듭니다.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=0#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="sales_north, sales_south, finance, support 네 칸이 같은 쇼핑몰 그래프에서 서로 다른 부분을 봄" width="100%"></a></p>

일반 PostgreSQL, Neo4j Enterprise, Memgraph 위의 쇼핑몰, 문서 권한을 따르는 청크 등 다른 데모도 합성 데이터로 Docker 명령 하나에 돌아갑니다. **[데모 목록과 실행 방법](https://github.com/workdd/governed-ontology/tree/main/demos)**

## NVIDIA Auto Ontology 와 비교

관계 탐지 밖까지 포함한 전체 비교(목적, 접근, 이력, 승인, LLM 의존, 각자 나은 점, 같이 쓰는 방법): **[docs/comparison-auto-ontology.ko.md](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md)** ([사이트에서 보기](https://workdd.github.io/governed-ontology/comparison-auto-ontology.ko.html)).

두 도구 모두 스키마에 선언되지 않은 관계를 찾으므로 그 부분을 측정했습니다. 공개 [BIRD](https://bird-bench.github.io/) 데이터베이스 70개(dev 10개, train 60개)에서 외래 키를 지우고 정답으로 썼습니다(컬럼 쌍 637개). LLM 호출은 모두 같은 Claude 모델을 썼습니다.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg" alt="BIRD 데이터베이스 70개의 선언된 키 637개: governed-ontology 418개, Auto Ontology 303개 발견, LLM 호출 70번 대 2,770번" width="100%"></p>

- 선언된 키 637개 중 governed-ontology 는 418개(66%), Auto Ontology 는 303개(48%)를 찾았습니다. 함께 찾은 것이 249개, governed-ontology 만 찾은 것이 169개, Auto Ontology 만 찾은 것이 54개, 둘 다 놓친 것이 165개입니다.
- 정밀도는 93% 대 89% 입니다(틀린 엣지 31개, 37개). 틀린 엣지 중에는 `tags.wikipostid -> posts.id` 처럼 실제로 참조하지만 BIRD 가 선언하지 않은 관계도 있습니다.
- LLM 호출은 70번 대 2,770번, 시간은 12분 대 152분입니다. Auto Ontology 의 호출에는 용어, 지표, 설명 생성도 들어 있습니다. governed-ontology 는 이것을 `--llm-describe` 로 만들고 0.6.0 부터 기본으로 켜져 있습니다. 이 비교는 그것 없이 돌렸습니다.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg" alt="DB 별 재현율: governed-ontology 가 높은 DB 31개, 같은 DB 30개, Auto Ontology 가 높은 DB 9개" width="100%"></p>

- DB 별로 보면 governed-ontology 가 더 많이 찾은 DB 가 31개, Auto Ontology 가 더 많이 찾은 DB 가 9개, 같은 DB 가 30개입니다.
- governed-ontology 가 뒤처진 키는 대부분 기본키나 유니크 키가 아닌 컬럼을 가리키는 키(governed-ontology 는 이 두 가지로만 연결합니다), 복합키, `c_nationkey -> n_nationkey` 처럼 자기 테이블 이름이 붙은 컬럼입니다. 사례와 DB 별 결과: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)

같은 비교를 codebase_community 그래프로 그리면 다음과 같습니다(전체 DB: [bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)).

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg" alt="codebase_community 테이블 그래프, 키마다 어느 도구가 찾았는지 색으로 표시" width="100%"></p>

- `users` 로 가는 키는 두 도구 모두 찾았습니다. `posts` 로 가는 키 중 자기 참조 `posts.parentid` 를 포함한 4개를 Auto Ontology 가 놓쳤고, governed-ontology 는 13개를 모두 찾았습니다.
- 다른 방식(dev 10개 기준): 테이블마다 한 번 호출하는 `--llm-propose`(68번)는 키를 하나 더 찾습니다. LLM 판정(`--llm`)을 더하면 호출만 367번 늘고 찾은 키는 같습니다([bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)).
- [#38](https://github.com/workdd/governed-ontology/issues/38) 이후, 코드에 이름 규칙이 없는 상태로 측정했습니다. dev 의 Auto Ontology 결과는 이전 실행 결과이고, train 은 같은 Auto Ontology 커밋으로 돌렸습니다. recall 은 낙관적인 값으로 보세요. BIRD 의 컬럼 이름은 대부분의 레거시 스키마보다 깔끔합니다. 명명 관례 단계는 dev 10개로 이전에 측정한 뒤 설계했고, train 60개는 이번 측정 전에 쓰지 않았습니다.

방법, 주의할 점, 재현 명령: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)

| | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) | governed-ontology |
| --- | --- | --- |
| 목적 | text-to-SQL 에이전트를 위한 맥락: 용어, 매핑, 지표, 계보 | 접근 권한과 이력을 PostgreSQL 이 강제하는 그래프 |
| 관계 | 모델이 외래 키 후보를 제안하고, 데이터로 확인되면 남김 | LLM 이 한 번 읽은 스키마의 명명 관례, 또는 판정하거나 제안하는 LLM. 모든 후보는 값 포함 검사를 통과해야 함 |
| 접근 권한 | 앱에서 로그인한 사용자 권한으로 MCP 호출 실행 | 모든 라벨에 GRANT, 행 수준 보안, 행 ACL. `audit` 가 역할별로 검사 |
| 시점 | README 에 설명 없음 | 모든 행에 유효 시점 버전. `as_of` 로 과거 어느 시점이든 조회 |
| 용어와 설명 | 스키마, 메타데이터, 쿼리 이력에서 모델이 초안 작성, 전문가가 인증 | `init` 이 컬럼 주석과 LLM 으로 초안 작성, 스펙과 함께 승인, DB 가 역할별로 걸러 제공 |
| 변경 검토 | 전문가가 UI 나 API 로 용어를 인증 | 서로 다른 DB 역할이 스펙 버전을 제안하고 승인. 트리거가 강제 |
| 실행 형태 | 웹 앱, 백엔드, 수집, MCP 서비스 | 데이터베이스에 붙는 Python 패키지 하나 |

에이전트가 SQL 로 비즈니스 질문에 답해야 하면 Auto Ontology 를 쓰세요. 그래프가 사용자마다 볼 수 있는 것만, 묻는 시점 기준으로 보여 줘야 하면 governed-ontology 를 쓰세요.

## 접근 권한과 버전 한눈에 보기

**역할이 보는 행.** 읽기 권한자의 Cypher 조회는 쿼리 모양과 상관없이 PostgreSQL 에서 같은 검사를 거칩니다.

```mermaid
flowchart TD
  q["역할이 Cypher 실행: MATCH (n), MATCH (n:Label), ()-[e]->(), 또는 경로"] --> g{"GRANT: 이 역할이나 이 역할이 속한 역할이 라벨의 읽기 권한자인가?"}
  g -- "아니오" --> deny1["거부: 라벨 매치는 권한 오류, 라벨 없는 매치는 행을 건너뜀"]
  g -- "예" --> acl{"행 ACL: 역할이 행의 역할 region_{value} 의 멤버인가?"}
  acl -- "아니오, 또는 값이 NULL 이고 if_missing 이 deny" --> hide1["행 숨김"]
  acl -- "예, 또는 값이 NULL 이고 if_missing 이 readers, 또는 라벨에 행 ACL 이 없음" --> vt{"유효 시점: _valid_from ≤ as_of 이고, _valid_to 가 없거나(현재 유효) as_of < _valid_to 인가?"}
  vt -- "아니오" --> hide2["행 숨김: 그 시점에 없던 행"]
  vt -- "예" --> edge{"행이 엣지인가?"}
  edge -- "아니오" --> ok["행 반환"]
  edge -- "예" --> ends{"양 끝 버텍스가 같은 규칙으로 보이는가?"}
  ends -- "아니오" --> hide3["엣지 숨김: 숨긴 버텍스 id 가 새지 않음"]
  ends -- "예" --> ok
  q -. "가변 길이 경로나 그래프 통계" .-> vle{"역할이 어느 그래프의 vle_roles 에 있는가?"}
  vle -- "아니오" --> deny2["거부: EXECUTE 회수"]
  vle -- "예" --> trusted["실행: 그래프 전체를 볼 수 있다고 신뢰"]
  classDef pass fill:#e6f4ea,stroke:#34a853,color:#111
  classDef block fill:#fce8e6,stroke:#d93025,color:#111
  class ok,trusted pass
  class deny1,deny2,hide1,hide2,hide3 block
```

**온톨로지 버전의 흐름.** 트리거가 단계마다 강제하므로 클라이언트가 단계를 건너뛸 수 없습니다.

```mermaid
stateDiagram-v2
  [*] --> review: ontology propose (버전이 더 새로워야 함)
  review --> review: 현재 정책이 지정한 역할이 승인, 제안자는 불가
  review --> certified: 유효 승인 수 ≥ min_approvals (이전과 새 정책 중 엄격한 쪽)
  review --> rejected_stale: 더 새 버전이 먼저 인증됨
  certified --> superseded: 더 새 버전이 인증됨
  certified --> applied: apply, apply_log 와 한 트랜잭션, 그래프별 잠금
  applied --> superseded: 더 새 버전이 인증됨
  superseded --> [*]
  rejected_stale --> [*]
  state "더는 승인할 수 없음" as rejected_stale
  state "인증 후 적용됨" as applied
```

권한이 어디서 오는지, 권한을 어떻게 회수하는지, `as_of` 타임라인: [docs/security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md)

## 문서

| | |
| --- | --- |
| [가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | 따라 하기, 온톨로지 스펙, 관계 추론(`--llm-naming`, `--llm`, `--llm-propose`, LLM 없는 `--vector`), 명령, 대시보드, MCP |
| [접근 제어와 버전 관리](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | 일반 RLS 가 열어 두는 Cypher 경로, 권한 회수, 거버넌스 규칙, 구조, 한계 |
| [벤치마크](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | BIRD 비교 실행과 채점 방법 |
| [NVIDIA Auto Ontology 와 비교](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md) | 목적, 접근, 이력, 승인, LLM 의존을 나란히 비교, 각자 나은 점, 같이 쓰는 방법 |
| [설계 노트](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | 한국어 |

가이드, 보안 문서, 벤치마크 문서는 영어입니다. Auto Ontology 비교 문서는 영어판과 한국어판이 있습니다.

## 개발

```bash
uv sync
uv run pytest        # 통합 테스트가 Docker 로 apache/age:release_PG16_1.6.0 을 띄웁니다
```

## 라이선스

Apache-2.0
