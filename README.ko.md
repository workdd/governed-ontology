# governed-ontology

[English](https://github.com/workdd/governed-ontology/blob/main/README.md) | **한국어** | [简体中文](https://github.com/workdd/governed-ontology/blob/main/README.zh-CN.md)

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**AI 에이전트를 MCP 로 PostgreSQL 에 연결해도, 에이전트는 자기 DB 역할이 읽을 수 있는 것만 봅니다.** 명령 하나로 스키마를 통제되는 그래프로 만듭니다. 노드마다 누가 볼 수 있는지, 특정 날짜에 어떤 모습이었는지, 변경마다 누가 승인했는지를 관리합니다.

## 무엇을 막고 무엇을 아끼나

| | 없을 때 | 있을 때 | 화면 |
| --- | --- | --- | --- |
| 역할별 접근 관리 | Apache AGE 라벨 테이블에 행 수준 보안만 걸면 [Cypher 쿼리 5종 중 4종](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)이 볼 수 없어야 할 데이터를 돌려줍니다 | 5종 모두 막히거나 거부됩니다. 예시 쇼핑몰 감사에서 [검사 16개 중 누출 0개](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes) | [Access](https://workdd.github.io/governed-ontology/demo/#access) |
| 주기 적재 | 적재할 때마다 이전 값을 덮어써서 지난 보고서의 근거가 사라집니다. 아니면 날짜마다 전체 사본을 둬야 합니다 | 과거 시점을 그대로 조회합니다. 8번 적재하며 [확인한 모든 시점이 원본 사본과 일치](https://github.com/workdd/governed-ontology/pull/204)했습니다(역할 3개). 주문, 결제, 리뷰의 1%가 바뀐 적재는 [133 MB 그래프에 1.7 MB](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#keeping-and-reading-past-instants)를 더하고, 변경이 없으면 0 MB 입니다 | [Loads](https://workdd.github.io/governed-ontology/demo/#loads) |

**[라이브 데모](https://workdd.github.io/governed-ontology/demo/)**: 같은 그래프를 역할과 날짜를 바꿔 가며 봅니다.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="같은 Cypher 쿼리가 sales_north 에는 다른 행을 돌려주고, support 에는 거부되며, as_of 를 주면 1월의 이름을 돌려준다" width="100%"></p>

## NVIDIA Auto Ontology 와 비교

Auto Ontology 는 시맨틱 레이어 초안을 만들고 SQL 로 질문에 답하며, governed-ontology 는 그래프에서 누가 무엇을 어느 시점 기준으로 보는지, 누가 승인했는지를 통제합니다.

| 외래 키를 지운 공개 [BIRD](https://bird-bench.github.io/) 데이터베이스 70개 | governed-ontology | Auto Ontology |
| --- | --- | --- |
| 찾은 키 (전체 637개) | 418개 (66%) | 303개 (48%) |
| LLM 호출 | 70번 | 2,770번 |

Auto Ontology 의 호출에는 용어와 설명 생성도 들어 있어, 호출 수는 같은 작업이 아니라 비용을 비교한 값입니다. 도구마다 한 번씩 실행했고, Auto Ontology 는 v1.4.0 이전 커밋으로 측정했습니다.

**[전체 비교, 그림, 각자 나은 점](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md)** ([사이트에서 보기](https://workdd.github.io/governed-ontology/comparison-auto-ontology.ko.html))

## 빠른 시작

### 1. 예시 데이터로 둘러보기

Docker 만 있으면 됩니다. 실행한 뒤 출력되는 링크를 엽니다.

```bash
git clone https://github.com/workdd/governed-ontology.git
cd governed-ontology
docker compose up
```

### 2. 내 데이터베이스 연결

[uv](https://docs.astral.sh/uv/) 가 설치 과정 없이 실행하고, 맞는 Python 도 함께 받습니다. 앱이 접속 정보를 묻고, 누가 무엇을 읽게 되는지 보여 준 뒤 그래프를 만듭니다([자세히](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#start-on-your-own-machine)).

```bash
uvx governed-ontology start
```

에이전트를 연결하려면 명령으로 그래프를 만들고 MCP 서버를 등록합니다.

```bash
uvx governed-ontology quickstart --dsn postgresql://user:password@host/db --schema public --graph mygraph
claude mcp add mygraph -e ONTOLOGY_DSN='postgresql://...' -- uvx governed-ontology mcp --graph mygraph --allow-propose
# 그다음 Claude Code 에서 이렇게 요청합니다: fill in the descriptions for mygraph
```

`quickstart` 는 값을 채운 `claude mcp add` 줄을 출력합니다. 출력된 줄은 `governed-ontology` 가 설치된 환경 기준이므로, uv 로 실행할 때는 위처럼 `governed-ontology mcp` 앞에 `uvx` 를 붙입니다.

- **데이터베이스:** 확장이 없는 일반 PostgreSQL 이면 됩니다. 접속 계정은 스키마와 역할을 만들 수 있어야 합니다(역할은 `--approver` 로 대신 지정 가능). Apache AGE 확장이 있으면 그래프를 만들 때 superuser 가 필요하고, 읽을 때는 필요 없습니다.
- **읽기 권한:** 테이블에 `SELECT` 권한이 있는 역할이 그래프를 읽습니다.
- **API 키:** 필요 없습니다. 쓰던 에이전트가 설명을 제안하고, 사람이 승인합니다. `quickstart` 중에 모델이 설명을 쓰게 하려면 `ANTHROPIC_API_KEY` 를 설정합니다. 로컬 모델을 포함한 OpenAI 호환 엔드포인트는 `ONTOLOGY_LLM_ENDPOINT` 와 `ONTOLOGY_LLM_MODEL` 로 지정합니다([자세히](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#which-model-writes-the-descriptions)).

### 3. 팀 서버 운영

- **컨테이너 이미지:** `docker pull ghcr.io/workdd/governed-ontology` 로 받아 [팀에 앱을 엽니다](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team). 사람마다 자기 역할로 봅니다.
- **Helm 차트:** [`charts/governed-ontology`](https://github.com/workdd/governed-ontology/tree/main/charts/governed-ontology) 가 앱, REST API, 주기 적재를 Kubernetes 에서 실행합니다([설정값과 예시](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm)).

### 다른 설치 방법

```bash
pip install governed-ontology
```

Python 3.11 이상이 필요합니다. 더 낮은 버전에서 pip 는 `No matching distribution found` 라고만 알립니다. 설치한 뒤에는 위 명령을 `uvx` 없이 실행합니다.

## 목적별로 고르기

처음 써 볼 때는 `quickstart` 만으로 충분합니다. 필요한 행만 열어 보세요.

| 목적 | 방법 | 문서 |
| --- | --- | --- |
| PostgreSQL 만 쓴다 | 고를 것이 없습니다. Apache AGE 확장이 있으면 Cypher 로, 없으면 읽기 전용 SQL 로 조회합니다 | [그래프 저장소](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md#그래프-저장소), [Without AGE](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql) |
| Neo4j 를 쓴다 | 스펙에 `store: neo4j`. Enterprise 만 지원합니다 | [Neo4j Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise) |
| Memgraph 를 쓴다 | 스펙에 `store: memgraph`. Enterprise 만 지원하고, 라벨 단위 접근 제어와 현재 그래프 조회만 됩니다 | [Memgraph Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise) |
| 원본이 MariaDB, MySQL 이다 | `pip install 'governed-ontology[mariadb]'` 후 `--source mysql://...` | [원본](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md#원본), [MariaDB and MySQL sources](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources) |
| 외래 키가 선언되지 않은 오래된 DB 다 | `init --llm-naming`(Claude 가 명명 관례를 읽음) 또는 LLM 없는 `init --vector` | [Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations), [`--vector`](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#vector-candidates-no-llm) |
| 과거 시점을 조회한다 | 그때 유효했던 값은 `as_of`, 그때까지 적재된 값은 `known_at` | [과거 시점 보관과 조회](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md#과거-시점-보관과-조회), [적재와 시점](https://github.com/workdd/governed-ontology/blob/main/docs/load-and-time.md) |
| 변경에 승인이 필요하다 | `init`, `propose`, `approve`, `apply`, `load` 를 실제 검토자와 함께 하나씩 실행 | [단계별 실행](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md#내-데이터베이스에서-단계별로-실행), [접근 권한 구조](https://github.com/workdd/governed-ontology/blob/main/docs/access-control.md) |
| 팀이나 서비스가 함께 쓴다 | 앱은 `start --tokens`, 에이전트는 `mcp --http` 로 엽니다. 사람마다 키를 받아 자기 역할로 봅니다. REST 는 `api` | [팀에 앱 열기](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team), [Team server](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#one-server-for-a-team-http), [REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api) |
| 주기 적재와 관리 | cron, systemd, Helm 차트가 그래프마다 정한 주기로 `load` 를 실행합니다. 다음 실행, 신선도, 소요 시간, 실패 내역은 `dashboard` 와 `load-history` 에서 봅니다 | [주기 적재와 관리](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md#주기-적재와-관리), [예시 화면(예시 데이터)](https://workdd.github.io/governed-ontology/demo/#loads) |
| 배포한다 | 컨테이너 이미지, 앱과 REST API 와 정기 `load`, `status`, `audit` 용 Helm 차트 | [Deploy](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm), [Commands](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#commands) |

**상태: 알파.** CI 에서 PostgreSQL 16 과 AGE 1.6.0, AGE 없는 PostgreSQL 17 로 검증합니다. superuser, 테이블 소유자, `vle_roles` 의 역할은 그래프 전체를 보고, 읽기 역할도 라벨 이름 같은 카탈로그 메타데이터는 볼 수 있습니다: [위협 모델](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model). 우회 방법을 찾았다면 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)를 보세요.

## 문서

| | |
| --- | --- |
| [한국어 가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.ko.md) | 단계별 실행, 저장소, 원본, 하는 일, 접근 권한과 버전 그림 |
| [전체 가이드(영어)](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | 따라 하기, 온톨로지 스펙, 관계 추론, 명령, 대시보드, MCP, REST, 배포 |
| [접근 권한 구조](https://github.com/workdd/governed-ontology/blob/main/docs/access-control.md), [적재와 시점](https://github.com/workdd/governed-ontology/blob/main/docs/load-and-time.md) | 한국어 |
| [접근 제어와 버전 관리(영어)](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | 일반 RLS 가 열어 두는 Cypher 경로, 권한 회수, 거버넌스 규칙, 구조, 한계 |
| [데모](https://github.com/workdd/governed-ontology/tree/main/demos) | 저장소별 쇼핑몰, 문서 권한을 따르는 청크 |
| [에이전트 스킬](https://github.com/workdd/governed-ontology/tree/main/skills) | Claude Code 용 `governed-ontology-build`, `governed-ontology-describe`, `governed-ontology-query` |
| [벤치마크(영어)](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | BIRD 비교 실행과 채점 방법 |
| [설계 노트](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | 한국어 |

## 개발

```bash
uv sync
uv run pytest        # 통합 테스트가 Docker 로 apache/age:release_PG16_1.6.0 을 띄웁니다
```

## 라이선스

Apache-2.0
