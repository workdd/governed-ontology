# 가이드

[English](guide.md) | **한국어** | [简体中文](guide.zh-CN.md)

저장소, 원본, 단계별 실행을 한국어로 정리한 문서입니다. 명령과 옵션의 전체 설명은 영어 [Guide](guide.md)에 있고, 맨 아래 표에서 바로 갈 수 있습니다. [README](../README.ko.md)로 돌아가기.

## 내 데이터베이스에서 단계별로 실행

`quickstart` 는 이 단계를 한 번에 실행합니다. 스키마와 권한으로 스펙 초안을 만들고, 별도의 승인 역할로 버전 1을 승인하고, 접근 정책을 적용하고, 행을 적재한 뒤, 라벨을 가장 많이 읽는 reader 역할로 접속하는 `claude mcp add` 명령을 출력합니다. `governed-ontology start` 를 실행하면 같은 일을 브라우저에서 합니다. 누가 무엇을 읽게 되는지 먼저 보여 주고 나서 만듭니다. 팀에는 `start --tokens` 로 같은 앱을 열어 줍니다. 사람마다 키로 로그인해 자기 역할이 볼 수 있는 것만 봅니다([자세히](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team)). 다른 사람이 이 그래프를 쓰기 전에 `governance.approvers` 를 실제 검토자로 바꾸세요.

다른 사람도 쓸 그래프라면 단계를 하나씩 실행합니다:

```bash
pip install governed-ontology
ant auth login                                  # 또는 ANTHROPIC_API_KEY. --llm-naming 과 설명 초안에 씁니다. 다른 모델도 됩니다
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

합성 쇼핑몰 데이터베이스로 5분 안에 따라 하는 과정은 [영어 가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes)에 있습니다.

## 하는 일

**상태: 알파.** 모든 릴리스를 CI 에서 PostgreSQL 16, AGE 1.6.0 으로 검증하고, plain 저장소는 AGE 없는 PostgreSQL 17 로도 검증합니다. 읽기 역할은 어떤 형태의 Cypher 로도 숨은 행, 엣지, 경로에 닿을 수 없고, 에러를 이용해 숨은 값을 알아낼 수도 없습니다. 다만 PostgreSQL 이 모든 역할에 보여 주는 카탈로그 메타데이터, 즉 대략의 행 수, 라벨 이름, 정책 내용, 역할 이름은 보입니다. superuser, 테이블 소유자, `vle_roles` 의 역할은 그래프 전체를 볼 수 있는 신뢰 대상입니다. `init` 의 LLM 옵션은 실험 단계입니다. 자세한 내용은 [위협 모델](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model)에 있고, 우회 방법을 찾았다면 [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md)를 보세요.

**범위.** 관계형 데이터를 권한이 걸린 그래프로 옮기는 도구입니다. 테이블과 키는 라벨과 엣지가 되고, 접근 권한, 이력, 변경 승인이 함께 따라옵니다. 이 매핑 위에 라벨의 의미와 라벨로 정의한 업무 용어를 함께 둡니다. LLM 이 초안을 쓰고 스펙의 다른 부분과 같이 승인을 거치며, 역할마다 읽을 수 있는 라벨의 의미만 받습니다. 클래스 계층이나 공리 같은 온톨로지 제약은 모델링하지 않습니다.

| | |
| --- | --- |
| **원본에서 온톨로지 생성** | 테이블은 버텍스 라벨, 외래 키는 엣지 라벨이 되고, 원본의 `SELECT` 권한이 각 라벨의 읽기 권한자가 됩니다. |
| **선언되지 않은 관계** | 외래 키 없이 다른 테이블을 참조하는 컬럼을 스키마의 명명 관례(Claude 가 한 번 읽거나 사람이 씀)로 찾고 데이터로 확인합니다. 이름만으로 알 수 없는 컬럼은 Claude 가 판정할 수 있습니다. 추론한 엣지마다 근거가 검토 단계까지 따라갑니다. |
| **문서의 권한을 따르는 청크** | `row_acl: {from: EDGE}` 로 검색용 청크가 원래 문서의 권한을 엣지를 통해 상속하고 이력도 남습니다. 문서가 공유되면 그 시점부터 청크도 따라 공개됩니다. [예제](https://github.com/workdd/governed-ontology/tree/main/demos/notes) |
| **모든 Cypher 경로에서 지켜지는 권한** | 생성된 행 수준 보안이 라벨 있는 매치와 없는 매치, 엣지와 양 끝 노드를 모두 막고, RLS 를 무시하는 AGE 함수는 실행을 거부합니다. 원본 컬럼 값으로 행마다 볼 수 있는 역할을 정할 수 있습니다. 인덱스를 만들면 고객 2,000명, 주문 10,000건에서 읽기 역할의 고객 한 명 조회가 5 ms 입니다([한계](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#limits)). |
| **어느 시점이든 조회** | 적재할 때마다 바뀐 버텍스와 엣지를 새 버전으로 남깁니다. 라벨에 `updated_at` 같은 원본 변경 시각 컬럼을 지정하면 버전이 그 시각에 시작합니다. `governed_ontology.as_of` 설정 하나로 모든 쿼리가 과거 조회가 됩니다. |
| **승인을 거친 온톨로지 변경** | 새 온톨로지 버전은 제안되고, 다른 사람이 승인해 인증된 뒤에야 적용할 수 있습니다. 클라이언트가 아니라 PostgreSQL 이 강제합니다. |
| **권한을 따르는 의미** | `init` 이 설명, 동의어, 월매출 같은 업무 용어 초안을 씁니다. 컬럼 주석이 있으면 먼저 쓰고, 나머지는 설정한 모델(Claude, 또는 로컬을 포함한 OpenAI 호환 엔드포인트)이 씁니다. 모델이 없어도 그래프는 만들어지고, 쓰던 에이전트가 MCP 로 설명을 제안할 수 있습니다. 스펙과 함께 승인되고, DB 가 역할마다 읽을 수 있는 라벨의 설명과, 가리키는 라벨을 모두 읽을 수 있는 용어만 내줍니다. |
| **유출 감사** | `audit` 가 역할마다 그래프를 조회해 승인된 스펙이 허용하는 범위와 비교하고, 스펙에 없는 권한도 보고합니다. |

## 그래프 저장소

그래프는 Apache AGE(Cypher 로 조회)나 일반 PostgreSQL 테이블(읽기 전용 SQL 과 이웃, 경로 조회)에 둡니다. 일반 PostgreSQL 저장소는 확장이 필요 없어서 AGE 를 설치할 수 없는 관리형 PostgreSQL 서비스에서도 쓸 수 있습니다. 두 저장소 모두 같은 spec, 승인, 행 수준 보안, 이력, audit 을 씁니다. AGE 가 없는 DB 에서는 따로 설정하지 않아도 일반 PostgreSQL 저장소를 씁니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql)). 그래프를 Neo4j Enterprise 에 둘 수도 있습니다. 이때 접근은 Neo4j 자체 권한이 강제하고, 승인, 적재 기록, 역할 멤버십은 PostgreSQL 에 남습니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise)). Memgraph Enterprise 에도 같은 방식으로 둘 수 있으며, 접근 제어는 라벨 단위까지입니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise)).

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

## 원본

`init`, `grants`, `load`, `simulate` 이 읽는 관계형 원본은 PostgreSQL 이나 MariaDB/MySQL 입니다. 그래프는 위 저장소 중 하나에 둡니다.

| 원본 | `--source` | 읽기 권한(readers)을 가져오는 곳 | CI 시험 |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | 테이블 ACL (`SELECT` 권한) | PostgreSQL 16, 17 |
| MariaDB, MySQL | `mysql://user:password@host:3306/database`, `pip install 'governed-ontology[mariadb]'` 필요 | `mysql.tables_priv`, `mysql.db`, `mysql.columns_priv`. 접속 계정에 이 표의 `SELECT` 를 주지 않으면 readers 를 확인할 수 없다고 알리고, `load` 는 그 결과로 권한을 회수하지 않습니다 | MariaDB 11.4. MySQL 은 같은 드라이버와 카탈로그를 쓰지만 CI 에서 돌리지 않습니다 |

MariaDB 에서는 데이터베이스가 스키마 역할을 합니다(`--schema` 기본값은 DSN 의 데이터베이스). 권한 대상의 호스트는 버립니다(`'alice'@'%'` 는 역할 `alice` 이고, 그래프 DB 에 같은 이름의 역할이 있어야 합니다). 관계 후보는 그래프 키처럼 대소문자를 구분해 정확히 비교합니다([가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources)).

## 접근 정책을 생성하는 이유

AGE 라벨 테이블에 행 수준 보안을 켜는 것만으로는 부족합니다. PostgreSQL 16, AGE 1.6.0 에서 측정해 보면, 볼 권한이 없는 행에 다음 경로로 닿을 수 있습니다.

- **라벨 없는 `MATCH (n)`.** 부모 테이블 `_ag_label_vertex` 를 읽는데, 여기에는 라벨 테이블의 정책이 적용되지 않습니다.
- **`MATCH ()-[e]->()`.** 부모 엣지 테이블을 읽고, 한쪽 끝이 숨겨진 엣지도 그 버텍스의 id 를 돌려줍니다.
- **가변 길이 경로와 그래프 통계** (`[*2]`, `vertex_stats`, `age_graph_stats`). AGE 의 전역 그래프 캐시를 읽는데, 이 캐시는 행 수준 보안을 무시하므로 경로가 숨은 버텍스를 지나갑니다. AGE master 는 [apache/age#2561](https://github.com/apache/age/pull/2561) 로 고쳤지만, 아직 어느 릴리스에도 들어가지 않았습니다(1.8.0 까지 해당).

governed-ontology 는 앞의 두 경로를 막는 정책을 생성하고, 세 번째 경로의 함수는 실행 권한을 회수합니다. `audit` 는 승인된 스펙의 읽기 역할마다 그래프를 조회해 스펙이 허용하는 범위와 비교합니다. 다른 역할은 `--role` 로 추가합니다. 측정 결과: [접근 정책을 생성하는 이유](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated)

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
  vt -- "예" --> then{"과거의 행: 그 시점의 권한과 현재 권한이 둘 다 허용하는가(라벨 읽기 권한자, 행 ACL)?"}
  then -- "아니오" --> hide4["행 숨김: 나중에 받았거나 그 뒤 회수된 권한"]
  then -- "예, 또는 현재 행" --> edge{"행이 엣지인가?"}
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
  class deny1,deny2,hide1,hide2,hide3,hide4 block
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

권한 구조는 [access-control.md](access-control.md), 적재와 시점 조회는 [load-and-time.md](load-and-time.md)에 한국어로 자세히 있습니다.

## 주기 적재와 관리

governed-ontology 가 스스로 적재를 시작하지는 않습니다. cron, systemd 타이머, 워크플로 도구, Kubernetes CronJob 이 `load` 를 실행합니다. governed-ontology 는 실행을 모두 기록하고, 그래프마다 주기가 지켜지는지 보여 줍니다.

### Helm 으로

그래프마다 CronJob 한 벌이 생기고, 저장소 종류는 상관없습니다.

```bash
kubectl create secret generic graph-secrets \
  --from-literal=LOAD_DSN=postgresql://graph_owner:...@db/app --from-literal=ONTOLOGY_SOURCE_DSN=postgresql://... \
  --from-literal=GOVERNED_ONTOLOGY_NEO4J_USER=neo4j --from-literal=GOVERNED_ONTOLOGY_NEO4J_PASSWORD=...
```

```yaml
# values.yaml
existingSecret: graph-secrets
timeZone: Asia/Seoul            # 모든 schedule 에 적용. 비우면 클러스터 기준(대개 UTC)
load: {enabled: true}
status: {enabled: true}         # 오래된 그래프가 있으면 Job 이 실패해 알림으로 이어진다
graphs:
  - name: shopgraph             # AGE 나 일반 PostgreSQL: 더 정할 것이 없다
    load: {schedule: "0 * * * *", maxAge: 2h}
    status: {schedule: "30 * * * *", maxAge: 2h}
  - name: supplygraph           # store: neo4j
    load: {schedule: "0 2 * * *", maxAge: 26h}
    neo4j: {uri: "neo4j+s://graph.example:7687", database: supply}
  - name: partsgraph            # store: memgraph
    load: {schedule: "30 3 * * 0", maxAge: 8d}
    status: {schedule: "0 6 * * 0", maxAge: 1d}
    memgraph: {uri: "bolt+s://graph.example:7687"}
    existingSecret: parts-secrets   # 별도 DSN 과 GOVERNED_ONTOLOGY_MEMGRAPH_USER, _PASSWORD
```

```bash
helm install graphs charts/governed-ontology -f values.yaml --set api.enabled=false
```

항목에 적지 않은 값은 차트의 같은 이름 값을 따릅니다. 그래프가 하나면 `graphs` 를 비우고 `graph`, `load.schedule` 을 정하고, Neo4j 나 Memgraph 면 `neo4j.uri` 나 `memgraph.uri` 를 더합니다. `maxAge` 는 주기에 적재 시간을 더한 값으로 잡으세요. 주기와 같게 두면 적재가 도는 동안 매번 오래됨으로 보입니다.

### cron, systemd, 직접 만든 CronJob 으로

```bash
# cron: every night at 2:00, then check at 3:00 that it ran
0 2 * * * flock -n /tmp/shopgraph.load governed-ontology load --graph shopgraph --scheduled-by "0 2 * * *" --time-zone Asia/Seoul --max-age 26h
0 3 * * * governed-ontology status --graph shopgraph --max-age 1d || alert "shopgraph is stale"
```

`--scheduled-by`, `--time-zone`(기본 UTC), `--max-age` 는 아무것도 예약하지 않습니다. 실행과 함께 기록되어 다음 실행, 놓친 실행, 오래된 데이터를 알려 주는 데 쓰입니다. 반복 적재에는 `--as-of` 를 넣지 않습니다.

```ini
# /etc/systemd/system/shopgraph-load.service
[Service]
Type=oneshot
# ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN; Neo4j 면 GOVERNED_ONTOLOGY_NEO4J_URI, _USER, _PASSWORD 추가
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
              image: ghcr.io/workdd/governed-ontology:0.19.1
              args: [load, --graph, shopgraph, --scheduled-by, "0 2 * * *", --time-zone, Asia/Seoul, --max-age, 26h]
              envFrom: [{secretRef: {name: shopgraph-load}}]   # ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN, GOVERNED_ONTOLOGY_NEO4J_*
```

### 대시보드로 보기

```bash
governed-ontology dashboard --dsn "$ONTOLOGY_DSN" --graph shopgraph   # http://127.0.0.1:8765/#loads
governed-ontology load-history                                         # 같은 내용을 터미널에서
governed-ontology load-history --graph shopgraph --failed              # 실패만
```

예시 데이터로 그린 화면을 [라이브 데모](https://workdd.github.io/governed-ontology/demo/#loads)에서 볼 수 있습니다.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-loads.png" alt="예시 데이터의 Loads 화면: 그래프 네 개의 상태, 주기, 다음 실행. 아래에는 실행별 소요 시간 막대와 빨간색 실패, 오류 내용" width="100%"></p>

| 항목 | 뜻 |
| --- | --- |
| Data | `fresh`(초록): 마지막 성공이 `--max-age` 안. `stale`(빨강): 그보다 오래됐거나 성공한 적이 없음. `unknown`: 기준이 기록되지 않음. `dashboard --max-age 1d` 로 기준을 줄 수 있습니다 |
| missed a run | 예정 시각에서 10분이 지났는데 실행 기록이 없음 |
| Schedule, Next run | 마지막 주기 실행이 `--scheduled-by` 로 남긴 주기와, 그것으로 계산한 다음 시각 |
| 막대 그래프 | 실행마다 걸린 시간. 실패와 중단은 빨간색과 ✕ |
| Failures, Latest runs | 실패 이유, 읽은 원본 행 수, 새로 쓰고 닫은 버전 수, 시작한 주체(cron, manual) |

- **기록**: `load` 명령을 실행할 때마다 `governed_ontology.load_run` 에 한 줄이 남습니다. 실패한 적재와 강제 종료된 적재(`interrupted`)도 남습니다. 그래프 DB 에 접속하지 못했거나 스케줄러가 명령을 시작하지 못한 경우는 줄이 없고, 놓친 실행으로 보입니다.
- **권한**: 오류에 원본 테이블 이름이 나올 수 있어, 적재하는 계정(테이블 소유자), superuser, 그래프의 승인자만 봅니다. 그래프를 읽기만 하는 역할에게는 보이지 않습니다.
- **조회 전용**: 화면에서 적재를 시작할 수 없습니다.
- **감시**: 알림에는 `status --max-age` 를 씁니다. 오래됐으면 종료 코드 1 입니다.
- **주기의 하한**: 적재는 매번 원본 전체를 읽고 바뀐 것만 씁니다. 적재 시간보다 긴 주기를 잡으세요.

## 과거 시점 보관과 조회

나중에 어느 시점이 필요할지 모르면 주기 적재를 켜 둡니다. 적재할 때마다 다시 볼 수 있는 시점이 하나씩 생기고, `prune` 으로 지우기 전까지 남습니다.

```bash
governed-ontology timeline --graph shopgraph                           # 적재, 승인, 태그를 최신순으로 출력
governed-ontology tag january-close --graph shopgraph --as-of 2026-01-31 --note "월말 보고"
governed-ontology changes --graph shopgraph --from january-close --to 2026-04-01   # 두 시점 사이의 추가, 삭제, 변경. --to 를 빼면 현재
governed-ontology metric METRIC --graph shopgraph --as-of january-close  # 날짜나 태그 이름
governed-ontology snapshot --graph shopgraph --as-of 2026-01-31 --target shopgraph_jan   # prune 의 영향을 받지 않는 별도 사본
governed-ontology prune --graph shopgraph --keep-all 7d --keep-daily 90d --keep-monthly forever   # 미리보기. --yes 를 주면 삭제
```

`timeline` 은 돌아갈 수 있는 시점을 한 목록으로 보여 줍니다. CLI, MCP 도구 `timeline`, REST `GET /v1/timeline`, 대시보드 아래쪽 타임라인에서 같은 목록을 봅니다. 타임라인의 손잡이를 옮기면 View as 에서 고른 역할이 볼 수 있는 그 시점의 그래프가 그려집니다. Compare 를 누르면 두 시점의 차이가 그래프 위에 표시됩니다. 조회할 때는 MCP 와 REST 도구의 `as_of`, CLI 의 `--as-of` 에 시각이나 태그 이름을 넣고, SQL 에서는 `governed_ontology.as_of` 를 시각으로 설정합니다.

- **적재 주기가 시점 해상도입니다**: 적재 사이의 시점을 조회하면 앞선 적재가 읽은 값이 나옵니다. 그 사이에 바뀌었다가 되돌아간 값은 남지 않습니다. 1시간마다 적재하면 시간 단위로 돌아갈 수 있고, 분 단위로는 돌아갈 수 없습니다. 라벨에 `valid_from` 을 지정하면 적재 전 마지막 변경은 원본의 변경 시각으로 기록되지만, 같은 구간의 앞선 변경은 남지 않고 삭제는 적재 시각에 기록됩니다.
- **저장 공간**: 새로 생기거나 바뀐 행만 새 버전으로 씁니다. 바뀐 버텍스에 연결된 엣지도 새 버전이 됩니다. 버텍스와 엣지 480,500개(AGE 133 MB)인 합성 쇼핑몰에서 변경이 없으면 0 MB, 주문, 결제, 리뷰의 1%가 바뀌면 1.7 MB(1.3%), 엣지 130,000개가 연결된 상품 500개가 모두 바뀌면 48 MB(36%) 늘었습니다. 적재마다 바뀌는 컬럼(카운터, 마지막 접속 시각)은 엣지가 많이 연결된 라벨의 `properties` 에서 뺍니다.
- **태그**: 시점에 이름을 붙이고 정리 대상에서 뺍니다. 적재하는 계정과 그래프의 승인자가 만들고 지웁니다. `--as-of` 를 빼면 마지막 적재 시점에 붙습니다. 데이터를 복사하지 않고, 그 시점에 유효한 행을 지우지 않게만 합니다.
- **두 시점 비교**: `changes` 는 두 시점 사이에 추가, 삭제, 변경된 버텍스와 엣지를 라벨별 건수와 속성의 이전 값, 이후 값으로 보여 줍니다. MCP 도구 `changes`, REST `GET /v1/changes?from=...&to=...`, 대시보드 타임라인의 Compare 도 같은 결과를 냅니다. 각 시점을 그 시점의 권한으로 읽으므로, 담당 지역으로 옮겨 온 고객은 추가로 나오고 이전 지역은 나오지 않습니다. 한쪽 시점에 읽을 수 없던 라벨은 비교하지 않고 `not_compared` 에 이름을 적습니다. 주문의 고객이 바뀌면 엣지 하나가 삭제되고 하나가 추가됩니다. 두 시점 사이에 바뀌었다가 되돌아간 값은 나오지 않습니다. 온톨로지 버전 비교는 `diff` 로 합니다.
- **정리 정책**: `prune` 은 아래 기준으로 남길 적재를 고르고, 남길 시점에 필요 없는 과거 버전만 지웁니다. `--yes` 가 없으면 남는 적재, 온전히 볼 수 없게 되는 적재, 지울 버전 수만 보여 줍니다. Helm 차트에서는 `prune.enabled` 로 주기 실행합니다.
- **정리한 뒤**: 행이 지워진 시점은 `timeline` 에 thinned 로 나옵니다. MCP 와 REST 응답에는 온전히 볼 수 있는 가장 가까운 적재를 알려 주는 `warning` 이 붙고, 목록만 돌려주는 `neighbors` 와 사본을 만드는 `snapshot` 은 거부합니다. DB 에 직접 보낸 SQL 에는 경고가 없습니다.

| 옵션 | 남기는 적재 |
| --- | --- |
| `--keep-all 7d` | 최근 7일의 모든 적재 |
| `--keep-daily 90d` | 그보다 오래된 것은 90일까지 날마다 마지막 적재 |
| `--keep-monthly forever` | 그보다 오래된 것은 달마다 마지막 적재. `1500d` 처럼 기간을 주면 그때까지만 보관 |
| `--before 2025-01-01` | 위 세 옵션 대신 쓰는 기준 시각. 그 시각부터 모두 보관 |
| 항상 | 태그를 붙인 시점, 마지막 적재, 현재 행 |

하루와 한 달의 시작은 `--time-zone Asia/Seoul` 로 정합니다. 기본값은 UTC 입니다.

- **권한**: 과거의 행은 그 시점의 권한과 현재 권한이 둘 다 허용할 때만 보입니다. 라벨은 그 시점에 적재한 스펙 버전의 읽기 역할과 현재 권한을, 행은 그 시점 버전의 권한 값과 그 행의 최신 버전의 권한 값을 봅니다. 북부에서 2월에 남부로 옮긴 고객은 1월 시점에서 두 지역 역할을 모두 가진 역할에게만 보이고, 3월에 추가된 읽기 역할은 2월을 볼 수 없습니다. 역할 멤버십은 PostgreSQL 이 이력을 남기지 않아 현재 값을 씁니다.
- **0.17.0 까지와 다른 점**: 이전에는 현재의 라벨 권한과 그 시점의 행 권한 값만 봤습니다. 그래서 회수한 권한이 과거 시점에는 열려 있었습니다. 업그레이드한 뒤 그래프마다 `apply --reapply` 를 한 번 실행하면 정책이 바뀌고 이미 적재한 이력에도 적용됩니다. 이전 동작으로 되돌리는 설정은 없습니다. 옮긴 행의 과거를 봐야 하는 사람에게는 두 행 권한 역할을 모두 줍니다.
- **snapshot 의 권한**: 사본은 그 시점과 만든 날의 권한을 그대로 유지합니다. 원래 그래프에서 나중에 뺀 역할도 사본은 계속 읽으므로, 사본에서 권한을 따로 회수하거나 사본을 지워야 합니다.

## LLM 에이전트에서 쓰기

`governed-ontology mcp` 는 Claude Code, Claude Desktop, Cursor 같은 MCP 클라이언트에 그래프를 제공합니다. 데이터베이스 사용자 하나로 로그인하고 역할을 바꾸지 않으므로, 제한은 프롬프트가 아니라 PostgreSQL 에 있습니다. 에이전트가 숨은 행을 조회하도록 유도되더라도 그 사용자와 똑같이 권한 에러를 받거나 빈 결과를 받습니다. 쿼리는 읽기 전용 Cypher 이고, `as_of` 로 과거 시점도 조회합니다. 설정 방법: [에이전트에서 쓰기](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp)

## 데모

**[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/demo/)** 에서는 열두 번 적재한 합성 마켓의 그래프를 역할과 날짜를 바꿔 가며 봅니다. 짧은 둘러보기가 함께 나옵니다. 아래 그림의 작은 쇼핑몰은 [workdd.github.io/governed-ontology/demo/shop/](https://workdd.github.io/governed-ontology/demo/shop/) 에 있습니다. main 에 푸시할 때마다 CI 가 빈 PostgreSQL 과 AGE 에서 둘 다 다시 만듭니다.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="sales_north, sales_south, finance, support 네 칸이 같은 쇼핑몰 그래프에서 서로 다른 부분을 봄" width="100%"></a></p>

일반 PostgreSQL, Neo4j Enterprise, Memgraph 위의 쇼핑몰, 문서 권한을 따르는 청크 등 다른 데모도 합성 데이터로 Docker 명령 하나에 돌아갑니다. **[데모 목록과 실행 방법](https://github.com/workdd/governed-ontology/tree/main/demos)**

## 영어 가이드 바로 가기

| | |
| --- | --- |
| [The ontology spec](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#the-ontology-spec) | 스펙 형식, 행 ACL, 여러 스키마, 다시 초안 만들기 |
| [Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations) | 선언되지 않은 관계 찾기: `--llm-naming`, `--naming`, `--llm-propose`, `--llm`, `--vector` |
| [Meaning and terms](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#meaning-and-terms) | 설명, 업무 용어, 규칙, 지표 |
| [Commands](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#commands) | 명령 전체와 정기 적재 |
| [Dashboard](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#dashboard) | 대시보드와 데모 시나리오 |
| [MCP](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp) | 에이전트 연결, 팀용 HTTP 서버 |
| [REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api) | 서비스에서 쓰기 |
| [Deploy](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm) | 컨테이너 이미지와 Helm 차트 |
