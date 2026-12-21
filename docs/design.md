# governed-ontology 설계

Apache AGE 그래프를 원본 관계형 DB에서 만들면서, 원본 DB의 권한과 시점 이력을 그래프까지 가져가는 도구입니다.

## 01. 결론

- **만드는 것**: 원본 PostgreSQL 스키마에서 온톨로지 초안을 만들고, 승인된 온톨로지 버전만 AGE에 적용하며, 그래프 조회 권한(RLS 정책)과 시점 조회를 함께 생성하는 CLI와 Python 라이브러리
- **해결하는 문제**: (1) 보면 안 되는 노드가 Cypher 조회로 보이는 문제 (2) 특정 기간의 그래프를 다시 조회해야 하는 문제
- **설계의 근거가 된 사실**: AGE에서 RLS는 라벨 지정 조회에만 걸리고, 라벨 없는 조회와 엣지 순회는 부모 테이블 정책이 없으면 새어 나갑니다. 가변 길이 경로(`age_vle`)는 RLS를 아예 우회합니다. 따라서 정책은 사람이 손으로 쓰지 않고 도구가 생성하고, 생성 결과를 역할별 탐침 조회로 검사합니다

## 02. 목표와 범위

| 구분 | 내용 |
| --- | --- |
| 목표 | 원본 스키마에서 온톨로지 초안 생성 (테이블 → 노드 라벨, FK → 엣지 라벨) |
| 목표 | 원본 DB의 테이블 SELECT 권한을 라벨 단위 읽기 권한으로 가져오기 |
| 목표 | 행 단위 권한: 원본 컬럼 값으로 행마다 접근 role을 지정 |
| 목표 | 유효 시점 이력: 적재할 때마다 바뀐 노드와 엣지를 새 버전으로 남기고, `SET governed_ontology.as_of` 하나로 과거 시점 그래프 조회 |
| 목표 | 온톨로지 버전관리: 제안, 승인, 확정 단계와 버전 diff. 확정된 버전만 적용 |
| 목표 | 누수 검사: 각 role로 접속해 라벨 조회, 라벨 없는 조회, 엣지, 가변 길이 경로를 실행하고 기대치와 비교 |
| 목표 | 선언되지 않은 관계 추론: 명명 관례, LLM 판정, LLM 제안. 모든 후보는 값 포함 검사를 통과해야 함 (`infer.py`) |
| 목표 | 의미 계층: 라벨 설명, 동의어, 업무 용어. 역할마다 읽을 수 있는 라벨의 의미만 제공 ([설계](superpowers/specs/2026-12-18-meaning-layer-design.md)) |
| 범위 밖 | 속성(컬럼) 단위 숨김. RLS는 행 단위이므로, 숨길 속성은 별도 라벨로 분리하도록 안내 |
| 범위 밖 | 원본 DB의 RLS 정책 번역, 웹 UI, Neo4j 지원 |
| 실패로 보는 것 | 정책을 적용했는데 어떤 조회 경로로든 숨긴 행이 보이는 상태. 이 경우를 audit가 반드시 잡아야 함 |

## 03. spike 결과 (PG16, AGE 1.6.0)

| 조회 경로 | 라벨 테이블 RLS만 | 부모 테이블 정책, 엣지 양 끝 조건 추가 | `age_vle` EXECUTE 회수 |
| --- | --- | --- | --- |
| `MATCH (n:Label)` | 차단 | 차단 | 차단 |
| `MATCH (n)` | 누수 | 차단 | 차단 |
| `MATCH ()-[e]->()` | 누수 | 차단 | 차단 |
| `MATCH ()-[*2]->()` | 누수 | 누수 (숨긴 노드를 거쳐 감) | 오류로 거부 |
| `vertex_stats(n)`, `age_graph_stats` | 누수 | 누수 (전역 그래프 캐시 사용) | 오류로 거부 |

- GUC(`SET app.tenant`) 기반 판정은 사용자가 값을 바꿀 수 있어 보안 경계가 되지 못합니다. 권한 판정은 `pg_has_role`, `has_table_privilege` 로 합니다
- 부모 테이블 정책에서 `has_table_privilege(tableoid, 'SELECT')` 로 라벨별 권한을 판정할 수 있습니다
- 시점(`governed_ontology.as_of`)은 보안 경계가 아니므로 GUC를 씁니다
- 구현 중 발견: 정책 보조 함수가 호출자의 `search_path` 로 실행되면, 자기 스키마를 가진 사용자가 가짜 `pg_has_role` 을 앞에 두어 행 권한과 승인 검사를 통과할 수 있었습니다. 모든 보조 함수와 트리거 함수에 `SET search_path = pg_catalog, pg_temp` 를 고정했고, 두 공격 모두 회귀 테스트로 남겼습니다
- 가변 길이 경로를 허용한 role 도 끝 노드는 RLS 로 걸러집니다. 다만 경로 중간의 숨긴 노드는 거쳐 가므로 전체를 봐도 되는 role 에만 허용합니다

## 04. 접근 방식

| 안 | 내용 | 판단 |
| --- | --- | --- |
| A. 정책 생성 + DB 집행 (채택) | 스펙에서 GRANT, RLS, 함수 권한 회수 SQL을 생성하고 PostgreSQL이 집행 | 기존 클라이언트를 그대로 쓰고, 집행 주체가 DB라 우회 경로가 적음 |
| B. 쿼리 게이트웨이 | 도구가 Cypher를 받아 재작성 후 실행 | Cypher 파싱과 재작성이 불안정하고, 직접 접속하면 우회됨 |
| C. 역할별 그래프 사본 | 역할마다 보이는 부분만 복사한 그래프 | 단순하지만 역할 수만큼 저장, 동기화 비용. 가변 길이 경로가 필요한 분석용 `snapshot` 으로만 제공 |

## 05. 구성

### 5.1 온톨로지 스펙 (`ontology.yaml`)

```yaml
graph: shop
version: 1
source: {schema: public}
governance: {approvers: [ontology_owner], min_approvals: 1}
policy: {vle_roles: [graph_admin]}
labels:
  Customer:
    kind: vertex
    source: {table: customers, key: [id]}
    properties: [id, name, region]
    readers: [sales, support]
    row_acl: {column: region, role: "region_{value}"}
  PLACED:
    kind: edge
    source: {table: orders, from: Customer, to: Order, from_columns: [customer_id], to_columns: [id]}
    readers: [sales]
```

### 5.2 권한 정책 생성 (`governed-ontology policy render|apply`)

| 대상 | 생성하는 SQL |
| --- | --- |
| 라벨 테이블 | `GRANT SELECT` 를 readers 에게. RLS 정책 = 행 ACL 통과 AND 시점 통과 |
| 부모 테이블 `_ag_label_vertex`, `_ag_label_edge` | RLS 정책 = `has_table_privilege(tableoid)` AND 행 ACL AND 시점 |
| 엣지 | 위 조건 AND 시작, 끝 노드가 모두 보일 때 |
| `age_vle`, `age_vertex_stats`, `age_graph_stats` | PUBLIC 에서 EXECUTE 회수, `vle_roles` 에만 부여 (DB 전체에 적용) |
| 쓰기 | readers 에게 INSERT, UPDATE, DELETE 를 주지 않음 |

행 ACL은 적재할 때 `_acl` 속성에 role 이름을 넣고, 정책은 그 role 의 멤버인지 확인합니다. 없는 role 이면 보이지 않습니다.

### 5.3 시점 이력 (`governed-ontology load --as-of`)

- 노드와 엣지마다 `_key`, `_valid_from`, `_valid_to` 속성을 둡니다
- 적재 시각 T에서 원본 상태와 현재 열린 버전을 비교합니다. 바뀐 행은 이전 버전을 T로 닫고 새 버전을 만듭니다. 없어진 행은 닫습니다. 끝 노드가 새 버전이 된 엣지는 새 버전 노드로 다시 연결합니다
- 따라서 어느 시점 t에서든 키마다 노드 버전이 하나만 보이고, 엣지는 그 시점의 노드 버전끼리 연결됩니다
- 적재 시각은 단조 증가해야 합니다. 적재 시점(트랜잭션 시간) 축은 `_loaded_at` 속성 자리만 둡니다
- `SET governed_ontology.as_of = '...'` 가 없으면 현재 시각 기준입니다
- `age_vle` 와 superuser 는 RLS 밖에 있으므로 시점 필터가 걸리지 않습니다. 가변 길이 경로가 필요하면 `governed-ontology snapshot --as-of` 로 시점 사본 그래프를 만듭니다

### 5.4 온톨로지 버전 승인 (`governed-ontology ontology propose|approve|status|diff`)

- `governed_ontology` 스키마에 `ontology_version`, `ontology_approval`, `apply_log` 테이블
- 승인자 신원은 DB 접속 role(`current_user`)입니다. 스스로 이름을 적는 방식이 아닙니다
- 승인자는 `governance.approvers` role 의 멤버여야 하고, 제안자와 달라야 합니다. 승인 수가 `min_approvals` 에 도달하면 확정됩니다
- `apply` 는 확정 버전만, 마지막 적용 버전보다 큰 버전만 받습니다
- diff 는 라벨, 속성, readers 변경을 보여 주고, readers 가 늘어난 변경은 권한 확대로 따로 표시합니다

### 5.5 원본 권한 가져오기 (`governed-ontology init`, `governed-ontology grants`)

- `init`: 원본 스키마의 테이블, PK, FK, 컬럼으로 스펙 초안을 만들고 readers 를 원본 권한에서 채웁니다
- `grants`: 기존 스펙의 readers 를 원본 권한과 비교해 차이를 보여 줍니다
- 컬럼 SELECT 권한이 없는 role 이 있으면 경고합니다 (속성 단위 숨김은 범위 밖)

### 5.6 누수 검사 (`governed-ontology audit`)

- owner 로 기대 가시 집합을 계산하고, 각 role 로 `SET ROLE` 한 뒤 네 가지 조회 경로를 실행해 비교합니다
- 기대보다 많이 보이면 누수(실패), 적게 보이면 과차단(경고)

### 5.7 선언되지 않은 관계 추론 (`init --llm-naming`, `--naming`)

- 후보 1, `name_rule`: 컬럼 이름이 스펙의 `naming` 패턴에 맞는 경우. 코드에 내장된 이름 규칙은 없습니다. `naming` 은 Claude 가 스키마를 한 번 읽고 만들거나(`--llm-naming`) 사람이 씁니다(`--naming`). 테이블 접두사, `{table}`, `{key}` 를 쓰는 컬럼 패턴, 약어와 단수형 사전으로 구성합니다. 값의 95% 이상이 상대 키에 있으면 채택합니다
- `naming` 이 없으면 이름 기반 후보는 없습니다. `{key}` 처럼 `{table}` 이 없는 패턴은 그 키 이름을 가진 테이블이 하나일 때만 적용합니다
- 후보 2, `value_only`: 이름은 무관하지만 타입 범주가 같고 값이 상대 키에 포함되는 경우. 작은 정수는 우연히 포함되기 쉬우므로 판정자(Claude)가 같은 의미라고 할 때만 채택합니다
- 판정자에게는 기본적으로 행 값을 보내지 않습니다. 스키마 정보(이름, 타입, 주석)와 데이터에서 잰 건수 두 개(확인한 고유 값 수, 그중 대상 키에 있는 수)만 보냅니다. 실제 값은 `--llm-samples` 를 줄 때만 보냅니다
- 거절, API 오류, 읽을 수 없는 응답은 모두 채택하지 않습니다
- 채택한 관계는 근거(`inferred`)를 단 엣지 라벨이 되고, `diff` 와 `propose` 에서 `[INFERRED]` 로 표시되어 승인자가 근거를 보고 판단합니다

### 5.8 그래프 저장소 백엔드 (`backend.py`)

- 원본 읽기(`introspect`), 관계 추론(`infer`, `judge`), 스펙(`spec`), 승인(`governance`)은 그래프 저장소와 무관하다. 승인 기록은 저장소가 무엇이든 PostgreSQL 에 둔다
- 그래프를 만들고, 적재하고, 권한을 걸고, 조회하는 일은 모두 `GraphBackend` 를 거친다: `apply`, `ensure_indexes`, `render`, `load`, `query`, `readable_labels`, `audit`, `grant_drift`, `snapshot`
- 지금 구현은 `AgeBackend` 하나이고, 기존 `policy`, `loader`, `audit`, `snapshot` 모듈을 호출한다
- 조회 오류는 `PermissionDenied`, `QueryError` 로 바꿔 올린다. MCP 서버와 대시보드는 psycopg 오류 대신 이 두 가지만 처리한다
- 구현은 `AgeBackend`, `PostgresBackend`, `Neo4jBackend` 셋이다. `Neo4jBackend` 는 그래프만 Neo4j Enterprise 에 두고, 승인, 적재 기록(`load_log`), 역할 멤버십(`pg_roles`)은 PostgreSQL 에 둔다. 적재기는 그래프 쓰기만 저장소 인터페이스로 받는다
- `MemgraphBackend` 는 `Neo4jBackend` 를 이어받아 Memgraph Enterprise 에 그래프를 둔다. PostgreSQL 역할마다 Memgraph 사용자 `go_<graph>__<role>` 하나에 `MATCH` 와 라벨, 엣지 타입 `READ` 만 직접 준다. Memgraph 권한은 속성 값을 조건으로 쓰지 못해 행 ACL 은 spec 단계에서 거부한다. Enterprise 권한은 라이선스상 이 프로젝트가 실측할 수 없어 `apply` 가 권한을 쓴 뒤 모든 독자를 탐침해 누출이 있으면 실패한다. Community 는 권한과 대행이 없어 apply 를 거부한다
- Neo4j 접근 제어: PostgreSQL 역할마다 Neo4j 역할과 사용자 `go_<graph>__<role>` 을 만들고 GRANT 만 쓴다. 행 ACL 은 `n._acl IN [소속 역할]` 로 apply 시점에 멤버십을 풀어 쓴다. 닫힌 버전은 `Label__closed` 로 옮겨 그래프 DB 에는 현재 그래프만 보인다. `as_of`, `known_at` 은 그 시점에 유효한 버전만 담은 시점 DB(`go-at.<graph hash>.<key>`)를 처음 조회할 때 만들고, 그래프 DB 의 독자 권한을 그대로 복사해 읽는다. Neo4j 권한은 시점을 조건으로 걸 수 없고(속성 조건은 GRANT 때의 리터럴 하나), 독자의 Cypher 에 시점 조건을 끼워 넣는 방식은 모든 질의에 대해 완전할 수 없어서다. `renamed_from` 은 옮기기 전에 이름 변경 계획을 마커 노드에 기록해, 중단된 apply 를 다시 실행하면 마저 옮긴다. Community 는 역할이 없어 apply 를 거부한다

## 06. 기술 선택

- Python 3.11 이상, `psycopg` 3, `PyYAML`, `click`. 패키지 관리는 `uv`
- 테스트는 pytest. 통합 테스트는 Docker 의 `apache/age:release_PG16_1.6.0` 컨테이너를 띄워 실행하고, Docker 가 없으면 건너뜁니다
- 예제 데이터는 직접 만든 합성 쇼핑몰 스키마만 씁니다
- 라이선스 Apache-2.0

## 07. 검증 상태

- 테스트 35개: 단위 19개, 실제 PG16 + AGE 1.6.0 컨테이너 통합 16개 (CLI 전체 흐름 포함)
- 통합 테스트가 확인하는 것: 라벨 권한, 행 권한, 숨긴 끝 노드의 엣지 차단, 라벨 없는 조회, 가변 길이 경로와 그래프 통계 거부, 정책을 빼면 audit 가 누수를 잡는지, 시점별 이름과 주문 수, 바뀐 고객 버전으로 엣지 이동, 시간 역행 적재 거부, 스냅샷, 승인 절차의 자기 승인 거부와 위조 차단, `search_path` 공격 두 가지, 일반 로그인 role 의 직접 조회
